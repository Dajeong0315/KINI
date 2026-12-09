"""Exercise the LG_KINI adapter against a dedicated greenfield rehearsal database."""

import json
import os
from io import BytesIO
from urllib.parse import urlsplit
from uuid import uuid4

import pytest
from werkzeug.security import generate_password_hash

from app.lg_kini import create_app
from app.services.meal_reporting import kst_today


ADMIN_DSN = os.getenv("KINI_GREENFIELD_TEST_ADMIN_URL")
APP_DSN = os.getenv("KINI_GREENFIELD_TEST_APP_URL")
pytestmark = pytest.mark.skipif(not (ADMIN_DSN and APP_DSN), reason="greenfield rehearsal DB required")


@pytest.mark.parametrize("operating", [False, True], ids=["preview", "lg_kini_v2"])
def test_external_meal_nutrition_is_saved_and_reported_by_family_member(monkeypatch, operating):
    import psycopg
    from psycopg.types.json import Jsonb

    for url in (ADMIN_DSN, APP_DSN):
        parsed = urlsplit(url)
        assert parsed.hostname == "kini-lg-kini-test-db" and parsed.path == "/greenfield_rehearsal"
    monkeypatch.setenv("KINI_DB_SCHEMA", "kini_private")
    monkeypatch.setenv("KINI_DB_BACKEND", "postgres")
    monkeypatch.setenv("KINI_SEED_DEMO", "0")
    monkeypatch.setenv("KINI_DATABASE_URL", APP_DSN)
    monkeypatch.setenv("KINI_GREENFIELD_SESSION_SECRET", "synthetic-lg-kini-test-session-secret")
    monkeypatch.delenv("PGPASSWORD", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    account, other_account, first, second, release = [uuid4() for _ in range(5)]
    name = f"outside-{account.hex[:8]}"
    food_id = f"test-food-{release.hex[:8]}"
    with psycopg.connect(ADMIN_DSN) as db:
        db.execute(
            """INSERT INTO kini_private.accounts(id,login_name,password_hash,household_name)
               VALUES (%s,%s,%s,'Test family'),(%s,%s,%s,'Other test family')""",
            (account, name, generate_password_hash("isolated-test-only"),
             other_account, name + "-other", generate_password_hash("isolated-test-only")),
        )
        db.execute(
            """INSERT INTO kini_private.members(id,account_id,name,age,allergy_status)
               VALUES (%s,%s,'아빠',40,'none'),(%s,%s,'아들',16,'none')""", (first, account, second, account),
        )
        db.execute("""INSERT INTO sources.registry(code,name,documentation_url,rights_status)
                      VALUES ('mfds_food_csv','Test food','https://example.com','approved') ON CONFLICT DO NOTHING""")
        db.execute(
            """INSERT INTO sources.releases(id,source_code,source_revision,status,published_at,import_reference)
               VALUES (%s,'mfds_food_csv',%s,'published',now(),'synthetic-test')""", (release, food_id),
        )
        db.execute(
            """INSERT INTO sources.active_data_releases(source_code,release_id) VALUES ('mfds_food_csv',%s)
               ON CONFLICT(source_code) DO UPDATE SET release_id=excluded.release_id""", (release,),
        )
        db.execute("INSERT INTO sources.source_records(release_id,external_id,kind,payload_json) VALUES (%s,%s,'food','{}')",
                   (release, food_id))
        db.execute(
            """INSERT INTO public.foods(release_id,external_id,name,basis_amount,basis_unit,energy_kcal,protein_g,
                                      sodium_mg,nutrition)
               VALUES (%s,%s,'돈가스',100,'g',140,4,300,%s)""",
            (release, food_id, Jsonb({"식이섬유_g": 1.5, "기준량": 100, "기준단위": "g"})),
        )

    if operating:
        from app.b_runtime import internal_app
        from app.services.lg_kini_api import permitted_route

        monkeypatch.setenv("KINI_DB_CONTRACT", "lg_kini_v2")
        monkeypatch.setenv("KINI_SESSION_SECRET", "synthetic-lg-kini-operating-secret")
        app = internal_app("rules-only")
        path = "/api/external-meals/catalog"
        save_path = path + "/records"
        assert all(permitted_route("POST", path + suffix) for suffix in ("/nutrition", "/identify", "/records"))
    else:
        app = create_app()
        path = save_path = "/api/external-meals"
    app.testing = True
    client = app.test_client()
    other = app.test_client()
    login = client.post("/api/auth/login", json={"login_name": name, "password": "isolated-test-only"})
    other_login = other.post("/api/auth/login", json={"login_name": name + "-other", "password": "isolated-test-only"})
    assert login.status_code == other_login.status_code == 200
    auth = {"Authorization": "Bearer " + login.json["access_token"]}
    other_auth = {"Authorization": "Bearer " + other_login.json["access_token"]}
    lookup_path = path + "/nutrition"
    lookup = client.post(lookup_path, headers=auth, json={"menu_name": "돈까스"})
    assert lookup.status_code == 200 and lookup.json["nutrition_storage_available"]
    assert lookup.json["suggested_amount"] is None
    assert lookup.json["selected"]["food_id"] == food_id
    assert client.post(lookup_path, headers=auth, json={"menu_name": "연결되지 않는 메뉴"}).json["foods"] == []

    def recognize(request, timeout):
        wire = json.loads(request.data)
        assert timeout < 20 and wire["store"] is False
        assert "household_id" not in wire and "participant_ids" not in wire
        content = wire["input"][0]["content"][0]
        if wire["text"]["format"]["name"] == "portion_amount":
            assert json.loads(content["text"]) == {"food": "돈가스", "unit": "g"}
            result = {"amount": 200}
        else:
            assert content["image_url"].startswith("data:image/jpeg;base64,")
            result = {"menu_name": "돈가스"}
        return BytesIO(json.dumps({"status": "completed", "output": [{"type": "message", "content": [{
            "type": "output_text", "text": json.dumps(result),
        }]}]}).encode())

    monkeypatch.setenv("OPENAI_API_KEY", "synthetic-photo-test")
    monkeypatch.setattr("app.services.lg_kini_catalog_meals.urlopen", recognize)
    reservations = []
    image = b"\xff\xd8\xffsynthetic-photo\xff\xd9"
    if operating:
        monkeypatch.setenv("KINI_B_AI_MODE", "real")
        monkeypatch.setenv("KINI_B_EXTERNAL_APPROVED", "1")
        monkeypatch.setenv("KINI_EXTERNAL_MEAL_ANALYSIS_ENABLED", "0")
        monkeypatch.setenv("OPENAI_MEAL_ANALYSIS_MODEL", "gpt-6-luna")
        monkeypatch.setattr("app.services.ai.call_budget.reserve", lambda *args: reservations.append(args))
        off = client.post(path + "/identify", headers=auth, content_type="image/jpeg", data=image)
        assert off.status_code == 503 and not reservations
        monkeypatch.setenv("KINI_EXTERNAL_MEAL_ANALYSIS_ENABLED", "1")
    identified = client.post(path + "/identify", headers=auth, content_type="image/jpeg", data=image)
    assert identified.json == {"menu_name": "돈가스"}
    lookup = client.post(lookup_path, headers=auth, json=identified.json)
    assert lookup.json["suggested_amount"] == 200
    if operating:
        assert len(reservations) == 2 and all(model == "gpt-6-luna" for _, _, model in reservations)

    record = {"request_id": str(uuid4()), "menu_name": identified.json["menu_name"],
              "meal_date": kst_today().isoformat(), "participant_ids": [str(first), str(second)], "input_method": "photo"}
    legacy = client.post(save_path, headers=auth, json={**record, "request_id": str(uuid4())})
    assert legacy.status_code == 201
    assert client.get("/api/reports/nutrition", headers=auth).json["external_nutrition_count"] == 0
    record["food_ref"] = {"food_id": food_id, "release_id": str(release)}
    record["portions"] = [{"member_id": str(first), "amount": 100, "unit": "g", "source": "user_entered"},
                          {"member_id": str(second), "amount": 200, "unit": "g", "source": "estimated"}]
    incompatible = [{**portion, "unit": "ml"} for portion in record["portions"]]
    assert client.post(save_path, headers=auth, json={**record, "portions": incompatible}).status_code == 409
    saved = client.post(save_path, headers=auth, json=record)
    assert saved.status_code == 201, saved.json
    retried = client.post(save_path, headers=auth, json={**record, "portions": record["portions"][::-1]})
    assert retried.status_code == 200 and retried.json == saved.json
    assert client.post(save_path, headers=auth, json={**record, "portions": record["portions"][:1]}).status_code == 409
    assert other.post(save_path, headers=other_auth, json=record).status_code == 403

    url = f"/api/meal-records/{saved.json['record_id']}"
    detail = client.get(url, headers=auth).json
    assert detail["nutrition_totals"]["energy_kcal"] == 420
    assert detail["nutrition_totals"]["fiber_g"] == 4.5
    assert detail["nutrition_totals"]["fat_g"] is None
    assert {item["member_id"]: item["portion"]["amount"] for item in detail["items"]} == {str(first): 100, str(second): 200}
    assert other.get(url, headers=other_auth).status_code == (403 if operating else 404)
    assert client.post(url + "/feedback", json={"taste": "good"}, headers=auth).status_code == 404
    history = client.get(f"/api/meal-records?member_id={second}", headers=auth).json
    assert {entry["record_id"] for entry in history["records"]} == {saved.json["record_id"], legacy.json["record_id"]}
    report = client.get("/api/reports/nutrition", headers=auth).json
    assert report["external_nutrition_count"] == 1
    assert report["nutrition_totals"]["energy_kcal"] == 420
    assert {m["member_id"]: m["nutrition_totals"]["energy_kcal"] for m in report["members"]} == {
        str(first): 140, str(second): 280,
    }
    individual = client.get(f"/api/reports/nutrition?member_id={second}", headers=auth).json
    assert individual["nutrition_totals"]["energy_kcal"] == 280
    assert other.get("/api/reports/nutrition", headers=other_auth).json["external_nutrition_count"] == 0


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
    pantry = f"pantry-{tag}"
    frozen = f"frozen-{tag}"
    recipe_id = f"sample-recipe-{tag}"
    allergen_recipe_id = f"sample-with-shrimp-{tag}"
    short_recipe_id = f"sample-short-recipe-{tag}"
    pantry_recipe_id = f"sample-pantry-recipe-{tag}"
    release_id = uuid4()
    safe_member_id = uuid4()
    with psycopg.connect(ADMIN_DSN) as db:
        for account, suffix in ((account_a, ""), (account_b, "-other")):
            db.execute(
                "INSERT INTO kini_private.accounts(id,login_name,password_hash,household_name) VALUES (%s,%s,%s,%s)",
                (account, name + suffix, generate_password_hash("isolated-test-only"), "Test family"),
            )
            db.execute("INSERT INTO kini_private.fridges(account_id,name) VALUES (%s,%s)", (account, "Test fridge"))
        with db.cursor() as cursor:
            cursor.executemany(
                "INSERT INTO public.ingredients(id,name,category,storage_type) VALUES (%s,%s,'test',%s)",
                [(ingredient, name, "refrigerated"), (pantry, pantry, "ambient"), (frozen, frozen, "frozen")],
            )
        db.execute(
            """INSERT INTO sources.registry(code,name,documentation_url,rights_status)
               VALUES ('mfds_recipe','Test recipes','https://example.com','approved') ON CONFLICT DO NOTHING""",
        )
        db.execute(
            """INSERT INTO sources.releases(id,source_code,source_revision,status,published_at,import_reference)
               VALUES (%s,'mfds_recipe',%s,'published',now(),'synthetic-test')""", (release_id, tag),
        )
        db.execute(
            """INSERT INTO sources.active_data_releases(source_code,release_id) VALUES ('mfds_recipe',%s)
               ON CONFLICT(source_code) DO UPDATE SET release_id=excluded.release_id""", (release_id,),
        )
        db.execute(
            """INSERT INTO sources.source_records (release_id,external_id,kind,payload_json)
               VALUES (%s,%s,'recipe','{}'),(%s,%s,'recipe','{}')""",
            (release_id, recipe_id, release_id, allergen_recipe_id),
        )
        db.execute(
            """INSERT INTO public.recipes(id,name,category,cooking_steps,nutrition,release_id,external_id,
                       estimated_cook_time_minutes,servings,ingredients)
               VALUES (%s,%s,'test',%s,%s,%s,%s,20,1,%s)""",
            (recipe_id, name, Jsonb([{"순서": 1, "설명": "채소 손질"}]),
             Jsonb({"열량_kcal": 125.5, "나트륨_mg": 0, "단백질_g": 2, "지방_g": 3, "탄수화물_g": 18,
                    "기준량": 1, "기준단위": "serving"}), release_id, recipe_id,
             Jsonb([{"식자재ID": ingredient, "이름": name, "중량_g": 50}, {"식자재ID": pantry, "이름": pantry}])),
        )
        db.execute(
            """INSERT INTO public.recipes(id,name,category,cooking_steps,nutrition,release_id,external_id,
                       estimated_cook_time_minutes,servings,ingredients,ingredients_text)
               SELECT %s,%s,category,cooking_steps,nutrition,release_id,%s,
                      estimated_cook_time_minutes,servings,ingredients,%s
               FROM public.recipes WHERE id=%s""",
            (allergen_recipe_id, allergen_recipe_id, allergen_recipe_id, "채소와 양념 (새 우 분말)", recipe_id),
        )
        db.execute(
            """INSERT INTO kini_private.members(id,account_id,name,age,allergy_status)
               VALUES (%s,%s,'규칙 확인용 가족',31,'none')""", (safe_member_id, account_a),
        )
        db.execute(
            "INSERT INTO public.recipes(id,name,category) VALUES (%s,%s,'test'),(%s,%s,'test')",
            (short_recipe_id, short_recipe_id, pantry_recipe_id, pantry_recipe_id),
        )
        with db.cursor() as cursor:
            cursor.executemany(
                """INSERT INTO public.recipe_ingredients
                   (recipe_id,line_no,ingredient_id,ingredient_name,quantity,unit,quantity_g)
                   VALUES (%s,%s,%s,%s,%s,%s,%s)""",
                [
                    (recipe_id, 1, ingredient, name, 20, "g", 20),
                    (recipe_id, 2, ingredient, name, 30, "g", 30),
                    (recipe_id, 3, pantry, pantry, 100, "ml", None),
                    (short_recipe_id, 1, ingredient, name, 70, "g", 70),
                    (short_recipe_id, 2, frozen, frozen, 40, "g", 40),
                    (short_recipe_id, 3, pantry, pantry, 100, "g", 100),
                    (short_recipe_id, 4, None, "미분류 양념", 25, "g", 25),
                    (pantry_recipe_id, 1, pantry, pantry, 20, "g", 20),
                ],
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
    member_conditions = {"household_id": str(account_a), "participant_ids": [member.json["id"]],
                         "meal_type": "dinner", "cook_time_limit_minutes": 30, "purchase_allowed": True}
    unknown = client.post("/api/recommendations", json=member_conditions, headers=auth).json
    assert unknown["recommendations"] == unknown["allergy_review_candidates"] == []
    assert "알레르기 확인" in unknown["message"]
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
    matching = client.get("/api/data/inventory/recipes", headers=auth).json
    assert [entry["external_id"] for entry in matching["ready"]] == [recipe_id]
    assert matching["ready"][0]["matched"] == [{"name": name, "needed_g": 50}]
    assert matching["ready"][0]["missing"] == matching["ready"][0]["unverified"] == []
    assert matching["ready"][0]["ambient"] == [pantry]
    assert [entry["external_id"] for entry in matching["needs_review"]] == [short_recipe_id]
    assert matching["needs_review"][0]["missing"] == [
        {"name": name, "storage_type": "refrigerated", "missing_g": 10, "available_g": 60},
        {"name": frozen, "storage_type": "frozen", "missing_g": 40, "available_g": 0},
    ]
    assert matching["needs_review"][0]["ambient"] == [pantry]
    assert matching["needs_review"][0]["unverified"] == ["미분류 양념 식자재 정보 확인 필요"]

    conditions = {"household_id": str(account_a), "participant_ids": [str(safe_member_id)], "meal_type": "dinner",
                  "cook_time_limit_minutes": 30, "purchase_allowed": False}
    response = client.post("/api/recommendations", json=conditions, headers=auth)
    assert response.status_code == 200, response.json
    assert response.json["ranking_source"] == "rules_only"
    assert response.json["status"] == "recommendations_available"
    assert {row["catalog_recipe_id"] for row in response.json["recommendations"]} == {recipe_id, allergen_recipe_id}
    assert response.json["recommendations"][0]["stock_status"] == "complete"
    assert client.post("/api/recommendations", json={**conditions, "cook_time_limit_minutes": 10},
                       headers=auth).json["recommendations"] == []
    review = client.post("/api/recommendations", json=member_conditions, headers=auth).json
    # Current contract preserves safe menus and blocks only conflicting starts.
    # This must match test_known_allergy_preserves_safe_menu_and_blocks_only_conflicting_start.
    assert review["requires_confirmation"] is True
    assert review["allergy_review_candidates"] == []
    reviewed = {row["catalog_recipe_id"]: row for row in review["recommendations"]}
    assert reviewed[recipe_id]["can_start_cooking"] is True
    assert reviewed[recipe_id]["allergen_conflicts"] == []
    assert reviewed[allergen_recipe_id]["can_start_cooking"] is False
    assert reviewed[allergen_recipe_id]["allergen_conflicts"] == ["새우"]

    other = app.test_client()
    other_login = other.post("/api/auth/login", json={"login_name": name + "-other", "password": "isolated-test-only"})
    other_auth = {"Authorization": "Bearer " + other_login.json["access_token"]}
    assert other.get("/api/data/inventory", headers=other_auth).json["items"] == []
    with psycopg.connect(ADMIN_DSN) as db:
        db.execute(
            """INSERT INTO kini_private.inventory_items(account_id,ingredient_id,name,quantity,unit)
               VALUES (%s,%s,%s,30,'g')""", (account_b, pantry, pantry),
        )
    other_matches = other.get("/api/data/inventory/recipes", headers=other_auth).json
    assert other_matches["ready"] == other_matches["needs_review"] == []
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
    recipe = client.get(f"/api/data/catalog/recipes/{recipe_id}", headers=auth)
    assert recipe.json["item"]["steps"] == ["채소 손질"]
    assert recipe.json["item"]["nutrition"] == {
        "energy_kcal": {"amount": 125.5, "basis_amount": 1, "basis_unit": "serving"},
        "protein_g": {"amount": 2, "basis_amount": 1, "basis_unit": "serving"},
        "fat_g": {"amount": 3, "basis_amount": 1, "basis_unit": "serving"},
        "carbohydrate_g": {"amount": 18, "basis_amount": 1, "basis_unit": "serving"},
        "sodium_mg": {"amount": 0, "basis_amount": 1, "basis_unit": "serving"},
    }
    recorded = {"request_id": str(uuid4()), "menu_name": "테스트 김밥", "meal_date": kst_today().isoformat(),
                "participant_ids": [member.json["id"], str(safe_member_id)], "input_method": "text"}
    saved_meal = client.post("/api/external-meals", headers=auth, json=recorded)
    assert saved_meal.status_code == 201, saved_meal.json
    again = client.post("/api/external-meals", headers=auth, json={
        **recorded, "participant_ids": recorded["participant_ids"][::-1],
    })
    assert again.status_code == 200 and again.json == saved_meal.json
    assert client.post("/api/external-meals", headers=auth, json={**recorded, "menu_name": "다른 메뉴"}).status_code == 409
    assert other.post("/api/external-meals", headers=other_auth, json=recorded).status_code == 403
    record_url = f"/api/meal-records/{saved_meal.json['record_id']}"
    external = client.get(record_url, headers=auth).json
    assert external["recipe_name"] == "테스트 김밥" and external["meal_type"] == "external"
    assert {item["member_id"] for item in external["items"]} == set(recorded["participant_ids"])
    assert all(item["servings"] is None for item in external["items"])
    assert other.get(record_url, headers=other_auth).status_code == 404
    history = client.get(f"/api/meal-records?member_id={safe_member_id}", headers=auth).json["records"]
    assert [item["record_id"] for item in history] == [external["record_id"]]
    assert client.get("/api/reports/nutrition", headers=auth).json["nutrition_totals"]["energy_kcal"] == 100

    photo_path = "/api/external-meals/identify"
    image = b"\xff\xd8\xffsynthetic-for-http-test\xff\xd9"
    assert client.post(photo_path, headers=auth, data=b"invalid", content_type="image/jpeg").status_code == 400
    assert client.post(photo_path, data=image, content_type="image/jpeg").status_code == 401
    monkeypatch.setenv("OPENAI_API_KEY", "synthetic-photo-test")

    def recognize(request, timeout):
        wire = json.loads(request.data)
        assert timeout < 20 and wire["store"] is False
        assert "household_id" not in wire and "participant_ids" not in wire
        assert wire["input"][0]["content"][0]["image_url"].startswith("data:image/jpeg;base64,")
        return BytesIO(json.dumps({"status": "completed", "output": [{"type": "message", "content": [{
            "type": "output_text", "text": json.dumps({"menu_name": "김밥"}),
        }]}]}).encode())

    monkeypatch.setattr("app.services.lg_kini_catalog_meals.urlopen", recognize)
    identified = client.post(photo_path, headers=auth, data=image, content_type="image/jpeg")
    assert identified.status_code == 200 and identified.json == {"menu_name": "김밥"}
    assert len(client.get("/api/meal-records", headers=auth).json["records"]) == 2
    photo_meal = client.post("/api/external-meals", headers=auth, json={
        **recorded, "request_id": str(uuid4()), "menu_name": "사용자가 확인한 김밥", "input_method": "photo",
    })
    assert photo_meal.status_code == 201
    assert client.get(f"/api/meal-records/{photo_meal.json['record_id']}", headers=auth).json["input_method"] == "photo"
    assert client.post("/api/auth/logout", json={}).status_code == 200
    assert client.get("/api/auth/session").status_code == 401

    with psycopg.connect(ADMIN_DSN) as db:
        assert db.execute(
            "SELECT count(*) FROM kini_private.inventory_events WHERE account_id=%s", (account_a,),
        ).fetchone()[0] == 2

    # Two simultaneous confirmations must deduct a fresh event exactly once.
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    concurrent_event = client.post(events, json={**staged, "client_event_id": str(uuid4()), "action": "stock_out"}, headers=auth)
    assert concurrent_event.status_code == 200
    confirm_url = f"{events}/{concurrent_event.json['event_id']}/confirm"
    confirmed_body = {"ingredient_id": ingredient, "inventory_item_id": stock_id, "quantity_g": 5}
    barrier = Barrier(2)
    def confirm_once(_):
        with app.test_client() as parallel_client:
            barrier.wait(timeout=10)
            response = parallel_client.post(confirm_url, json=confirmed_body, headers=auth)
            return response.status_code, response.json
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(confirm_once, range(2)))
    assert [status for status, _ in results] == [200, 200]
    assert results[0][1] == results[1][1]
    final_stock = client.get("/api/data/inventory", headers=auth).json["items"]
    assert [row["quantity_g"] for row in final_stock] == [55]
