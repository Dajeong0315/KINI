"""Exercise the LG_KINI adapter against a dedicated greenfield rehearsal database."""

import os
from urllib.parse import urlsplit
from uuid import uuid4

import pytest
from werkzeug.security import generate_password_hash

from app.lg_kini import create_app
from app.services.meal_reporting import kst_today


ADMIN_DSN = os.getenv("KINI_GREENFIELD_TEST_ADMIN_URL")
APP_DSN = os.getenv("KINI_GREENFIELD_TEST_APP_URL")
pytestmark = pytest.mark.skipif(not (ADMIN_DSN and APP_DSN), reason="greenfield rehearsal DB required")


def test_lg_kini_tables_and_stock_transactions(monkeypatch):
    import psycopg
    from psycopg.types.json import Jsonb

    # This test inserts synthetic accounts. Require the rehearsal service on both URLs.
    for url in (ADMIN_DSN, APP_DSN):
        parsed = urlsplit(url)
        assert parsed.hostname == "kini-lg-kini-test-db" and parsed.path == "/greenfield_rehearsal"
    monkeypatch.setenv("KINI_DB_SCHEMA", "kini_private")
    monkeypatch.setenv("KINI_DATABASE_URL", APP_DSN)
    monkeypatch.setenv("KINI_GREENFIELD_SESSION_SECRET", "synthetic-lg-kini-test-session-secret")
    monkeypatch.delenv("PGPASSWORD", raising=False)
    account_a, account_b = uuid4(), uuid4()
    tag = uuid4().hex[:7]
    name = f"sample-{tag}"
    ingredient = f"sample-ingredient-{tag}"
    with psycopg.connect(ADMIN_DSN) as db:
        for account, suffix in ((account_a, ""), (account_b, "-other")):
            db.execute(
                "INSERT INTO kini_private.accounts(id,login_name,password_hash,household_name) VALUES (%s,%s,%s,%s)",
                (account, name + suffix, generate_password_hash("isolated-test-only"), "Test family"),
            )
            db.execute("INSERT INTO kini_private.fridges(account_id,name) VALUES (%s,%s)", (account, "Test fridge"))
        db.execute("INSERT INTO public.ingredients(id,name,category) VALUES (%s,%s,%s)", (ingredient, name, "채소"))
        db.execute(
            "INSERT INTO public.recipes(id,name,category,cooking_steps) VALUES (%s,%s,'test',%s)",
            (f"sample-recipe-{tag}", name, Jsonb([{"순서": 1, "설명": "채소 손질"}])),
        )

    app = create_app()
    app.testing = True
    client = app.test_client()
    assert client.get("/fridge").status_code == 200
    assert client.get("/health/ready").status_code == 200
    assert client.get("/api/data/inventory").status_code == 401
    login = client.post("/api/auth/login", json={"login_name": name, "password": "isolated-test-only"})
    assert login.status_code == 200, login.json
    assert client.get("/api/auth/session").json["household_id"] == str(account_a)
    auth = {"Authorization": "Bearer " + login.json["access_token"]}
    assert client.get(f"/api/households/{account_b}", headers=auth).status_code == 403
    family = f"/api/households/{account_a}/members"
    member = client.post(family, json={"name": "가족 1", "age": 31}, headers=auth)
    assert member.status_code == 201, member.json
    update = client.patch(f"{family}/{member.json['id']}", json={"age": 32, "allergies": ["새우"]}, headers=auth)
    assert update.json["age"] == 32 and update.json["allergy_status"] == "declared"

    converted = client.post("/api/inventory/normalize", json={"name": name, "quantity": 0.1, "unit": "kg"}, headers=auth)
    assert converted.json["ingredient"]["ingredient_id"] == ingredient
    assert converted.json["conversion"]["quantity_g"] == 100

    events = "/api/data/inventory/events"
    staged = {"client_event_id": str(uuid4()), "detected_label": name, "source": "manual", "action": "stock_in"}
    first = client.post(events, json=staged, headers=auth)
    assert first.status_code == 200, first.json
    event_id = first.json["event_id"]
    repeated = client.post(events, json=staged, headers=auth)
    assert repeated.json["event_id"] == event_id
    assert client.post(events, json={**staged, "detected_label": "다른 재료"}, headers=auth).status_code == 409
    event_url = f"{events}/{event_id}/confirm"
    confirmation = {"ingredient_id": ingredient, "quantity_g": 100}
    saved = client.post(event_url, json=confirmation, headers=auth)
    assert saved.status_code == 200, saved.json
    assert client.post(event_url, json=confirmation, headers=auth).json == saved.json
    assert client.post(event_url, json={**confirmation, "quantity_g": 99}, headers=auth).status_code == 409

    stock_id = saved.json["inventory_item_id"]
    out = client.post(events, json={**staged, "client_event_id": str(uuid4()), "action": "stock_out"}, headers=auth)
    assert out.status_code == 200, out.json
    out_url = f"{events}/{out.json['event_id']}/confirm"
    out_body = {"ingredient_id": ingredient, "inventory_item_id": stock_id, "quantity_g": 40}
    out_result = client.post(out_url, json=out_body, headers=auth)
    assert out_result.status_code == 200, out_result.json
    assert client.post(out_url, json=out_body, headers=auth).json == out_result.json
    items = client.get("/api/data/inventory", headers=auth).json["items"]
    assert [(item["quantity_g"], item["location"]) for item in items] == [(60, "Test fridge")]
    assert items[0]["received_at"] == kst_today().isoformat()

    other = app.test_client()
    other_login = other.post("/api/auth/login", json={"login_name": name + "-other", "password": "isolated-test-only"})
    other_auth = {"Authorization": "Bearer " + other_login.json["access_token"]}
    assert other.get("/api/data/inventory", headers=other_auth).json["items"] == []
    assert other.post(event_url, json=confirmation, headers=other_auth).status_code == 404
    assert client.get("/api/meal-records", headers=auth).json["records"] == []
    units = {"energy_kcal": "kcal", "protein_g": "g", "carbohydrate_g": "g",
             "fat_g": "g", "sodium_mg": "mg", "sugar_g": "g"}
    pending = {key: {"status": "pending", "amount": None, "reason": "검증 전", "unit": unit}
               for key, unit in units.items()}
    pending["energy_kcal"] = {"status": "calculated", "amount": 100, "basis": {"source": "test"}, "unit": "kcal"}
    with psycopg.connect(ADMIN_DSN) as db:
        db.execute(
            """INSERT INTO kini_private.meals(account_id,member_id,meal_date,meal_slot,status,items,
                      save_request_key,payload_hash,confirmed_at)
               VALUES (%s,%s,%s,'dinner','confirmed',%s,%s,%s,now())""",
            (account_a, member.json["id"], kst_today(), Jsonb([{
                "id": str(uuid4()), "name": "시연 식사", "quantity": 1, "quantity_type": "servings",
                "nutrition": pending,
            }]), uuid4(), "0" * 64),
        )
    history = client.get("/api/meal-records", headers=auth).json["records"]
    assert len(history) == 1 and history[0]["recipe_name"] == "시연 식사"
    assert other.get("/api/meal-records", headers=other_auth).json["records"] == []
    totals = client.get("/api/reports/nutrition", headers=auth).json["nutrition_totals"]
    assert totals["energy_kcal"] == 100 and totals["protein_g"] is None
    recipe = client.get(f"/api/data/catalog/recipes/sample-recipe-{tag}", headers=auth)
    assert recipe.json["item"]["steps"] == ["채소 손질"]
    assert client.post("/api/auth/logout", json={}).status_code == 200
    assert client.get("/api/auth/session").status_code == 401

    with psycopg.connect(ADMIN_DSN) as db:
        assert db.execute(
            "SELECT count(*) FROM kini_private.inventory_events WHERE account_id=%s", (account_a,),
        ).fetchone()[0] == 2
