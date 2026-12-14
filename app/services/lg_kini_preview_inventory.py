"""Authenticated inventory operations on the LG_KINI stock and event tables."""

from datetime import date
from decimal import Decimal
import hashlib
import json
from uuid import UUID, uuid4

from flask import g, jsonify
from pydantic import BaseModel, ConfigDict, Field

from .inventory_events import DetectionEvent
from .lg_kini_preview_api import ScopeError, api, payload, session_required, uuid_value
from .meal_reporting import KST
from .private_nonces import inventory_nonce, runtime_key
from .unit_conversion import catalog_unit_rules


class NormalizeInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=100)
    quantity: Decimal = Field(gt=0, le=1000000, decimal_places=6)
    unit: str = Field(min_length=1, max_length=24)


class Confirmation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ingredient_id: str = Field(min_length=1, max_length=160)
    quantity_g: Decimal = Field(gt=0, le=1000000, decimal_places=6)
    inventory_item_id: UUID | None = None
    expiry_date: date | None = None


def quantity_grams(row):
    info = row["weight_info"]
    return info.get("grams") if info.get("status") in {"exact", "estimated"} else None


def inventory_rows():
    return g.db.execute(
        """SELECT i.id,i.name,i.ingredient_id,i.quantity,i.unit,i.weight_info,i.received_at,
                  c.category,c.storage_type,c.details->>'storage_class' AS storage_class,
                  i.expires_on,f.name AS fridge_name,to_jsonb(c)->>'image_url' AS image_url
           FROM inventory_items i LEFT JOIN public.ingredients c ON c.id=i.ingredient_id
           LEFT JOIN fridges f ON f.id=i.fridge_id AND f.account_id=i.account_id
           WHERE i.account_id=%s AND i.quantity>0 ORDER BY i.received_at NULLS LAST,i.id""",
        (g.account["id"],),
    ).fetchall()


def event_view(row):
    info = row["details"]
    status = {"pending": "pending_confirmation", "cancelled": "rejected", "success": "applied"}[row["status"]]
    return {
        "event_id": str(row["id"]), "status": status, "requires_confirmation": status == "pending_confirmation",
        "source": "yolo" if info["source"] == "vision" else "manual", "action": info["action"],
        "detected_label": info["label"], "inventory_item_id": info.get("item_id"),
    }


@api.get("/api/data/inventory")
@session_required
def inventory():
    events = g.db.execute(
        """SELECT id,status,details FROM operation_logs
           WHERE account_id=%s AND event_name='inventory_confirmation' AND category='workflow'
             AND status='pending' AND details->>'source'='vision'
           ORDER BY created_at LIMIT 100""",
        (g.account["id"],),
    ).fetchall()
    items = [{
        "id": str(row["id"]), "ingredient_id": row["ingredient_id"], "name": row["name"],
        "quantity": float(row["quantity"]), "unit": row["unit"], "quantity_g": quantity_grams(row),
        "category": row["category"],
        "received_at": row["received_at"].astimezone(KST).date().isoformat() if row["received_at"] else None,
        "location": row["fridge_name"], "expiry_date": row["expires_on"].isoformat() if row["expires_on"] else None,
        "capacity_storage_available": False, "quantity_details": {},
        "image_url": row["image_url"],
    } for row in inventory_rows()]
    return jsonify(items=items, pending_events=[event_view(row) for row in events],
                   pending_vision_count=len(events), source="lg_kini")


@api.post("/api/inventory/normalize")
@session_required
def normalize():
    obj = payload(NormalizeInput)
    matches = g.db.execute(
        """SELECT id,name FROM public.ingredients
           WHERE name=%s OR (jsonb_typeof(details->'기타이름')='array' AND (details->'기타이름') ? %s)
           ORDER BY (name=%s) DESC LIMIT 2""",
        (obj.name, obj.name, obj.name),
    ).fetchall()
    hit = matches[0] if matches and (len(matches) == 1 or matches[0]["name"] == obj.name) else None
    grams = None
    if hit:
        if obj.unit.lower() in {"g", "그램"}:
            grams = obj.quantity
        elif obj.unit.lower() in {"kg", "킬로그램"}:
            grams = obj.quantity * 1000
        else:
            rows = g.db.execute(
                """SELECT grams,basis_quantity,unit_name,is_estimated,source_payload
                   FROM public.ingredient_conversions WHERE ingredient_id=%s""",
                (hit["id"],),
            ).fetchall()
            rules = [rule for rule in catalog_unit_rules(rows, obj.unit) if rule['is_estimated'] is False]
            if len(rules) == 1:
                grams = round(obj.quantity * Decimal(str(rules[0]["grams"])) / Decimal(str(rules[0]["basis_quantity"])), 6)
    result = float(grams) if grams and grams <= 1000000 else None
    return jsonify(
        ingredient={"ingredient_id": hit["id"] if hit else None, "name": hit["name"] if hit else obj.name,
                    "match_status": "matched" if hit else "unknown"},
        conversion={"quantity_g": result}, requires_confirmation=result is None,
    )


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


@api.post("/api/data/inventory/events")
@session_required
def stage_inventory_event():
    from psycopg.types.json import Jsonb

    obj = payload(DetectionEvent)
    if obj.source not in {"yolo", "manual"}:
        raise ScopeError("시연 이벤트는 LG_KINI 실데이터에 등록할 수 없어요.")
    value = {
        "source": "vision" if obj.source == "yolo" else "manual",
        "action": obj.action, "label": obj.detected_label, "request_hash": digest(obj.model_dump(mode="json")),
    }
    account = g.account["id"]
    key = inventory_nonce(obj.client_event_id)
    g.db.execute(
        """INSERT INTO operation_logs(account_id,category,event_name,dedupe_key,status,details)
           VALUES (%s,'workflow','inventory_confirmation',%s,'pending',%s)
           ON CONFLICT (account_id,category,dedupe_key) WHERE dedupe_key IS NOT NULL DO NOTHING""",
        (account, key, Jsonb(value)),
    )
    row = g.db.execute(
        """SELECT id,status,details FROM operation_logs
           WHERE account_id=%s AND dedupe_key=%s AND category='workflow' AND event_name='inventory_confirmation'""",
        (account, key),
    ).fetchone()
    if not row or row["details"]["request_hash"] != value["request_hash"]:
        raise ScopeError("같은 요청 키로 등록된 내용이 달라요.", 409)
    return jsonify(event_view(row))


def locked_event(event_id):
    row = g.db.execute(
        """SELECT id,status,details,dedupe_key FROM operation_logs
           WHERE account_id=%s AND id=%s AND category='workflow' AND event_name='inventory_confirmation'
           FOR UPDATE""",
        (g.account["id"], uuid_value(event_id)),
    ).fetchone()
    if not row:
        raise ScopeError("재고 요청을 찾을 수 없어요.", 404)
    return row


@api.post("/api/data/inventory/events/<event_id>/confirm")
@session_required
def confirm_inventory_event(event_id):
    from psycopg.types.json import Jsonb

    obj = payload(Confirmation)
    row = locked_event(event_id)
    info = row["details"]
    fingerprint = digest(obj.model_dump(mode="json"))
    if row["status"] == "success":
        if fingerprint != info.get("confirmation_hash"):
            raise ScopeError("이미 다른 수량으로 반영된 요청이에요.", 409)
        return jsonify(event_view(row))
    if row["status"] != "pending":
        raise ScopeError("이미 취소된 요청이에요.", 409)
    account = g.account["id"]
    ingredient = g.db.execute("SELECT name FROM public.ingredients WHERE id=%s", (obj.ingredient_id,)).fetchone()
    if not ingredient:
        raise ScopeError("등록된 식재료를 선택해 주세요.")
    # Acquire the database function's account lock before reading the balance.
    g.db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,81202))", (str(account),))
    if info["action"] == "stock_in":
        if obj.inventory_item_id is not None:
            raise ScopeError("입고는 새 재고 항목으로 저장해 주세요.")
        fridges = g.db.execute("SELECT id FROM fridges WHERE account_id=%s LIMIT 2", (account,)).fetchall()
        item = g.db.execute(
            """INSERT INTO inventory_items(account_id,ingredient_id,name,quantity,unit,expires_on,received_at,fridge_id)
               VALUES (%s,%s,%s,0,'g',%s,now(),%s) RETURNING id,quantity,unit""",
            (account, obj.ingredient_id, ingredient["name"], obj.expiry_date, fridges[0]["id"] if len(fridges) == 1 else None),
        ).fetchone()
        delta = obj.quantity_g
    else:
        if obj.inventory_item_id is None or obj.expiry_date is not None:
            raise ScopeError("출고할 재고를 선택해 주세요.")
        item = g.db.execute(
            """SELECT id,quantity,unit FROM inventory_items
               WHERE account_id=%s AND id=%s AND ingredient_id=%s FOR UPDATE""",
            (account, obj.inventory_item_id, obj.ingredient_id),
        ).fetchone()
        if not item or item["unit"] != "g" or item["quantity"] < obj.quantity_g:
            raise ScopeError("남은 중량과 출고 가능한 재고인지 확인해 주세요.")
        delta = -obj.quantity_g
    g.db.execute(
        """SELECT apply_inventory_event(%s,%s,%s,%s,%s,NULL,
           jsonb_build_array(jsonb_build_object(
            'id',%s::text,'inventory_item_id',%s::text,'unit','g',
            'before',%s::numeric,'after',%s::numeric,'delta',%s::numeric)))""",
        (account, runtime_key(row["dedupe_key"]), fingerprint, info["action"], info["source"],
         str(uuid4()), str(item["id"]), item["quantity"], item["quantity"] + delta, delta),
    )
    confirmed = {**info, "item_id": str(item["id"]), "confirmation_hash": fingerprint}
    g.db.execute(
        "UPDATE operation_logs SET status='success',details=%s WHERE account_id=%s AND id=%s",
        (Jsonb(confirmed), account, row["id"]),
    )
    return jsonify(event_view({**row, "status": "success", "details": confirmed}))


@api.post("/api/data/inventory/events/<event_id>/reject")
@session_required
def reject_inventory_event(event_id):
    row = locked_event(event_id)
    if row["status"] == "success":
        raise ScopeError("이미 재고에 반영된 요청이에요.", 409)
    if row["status"] != "cancelled":
        g.db.execute(
            "UPDATE operation_logs SET status='cancelled' WHERE account_id=%s AND id=%s",
            (g.account["id"], row["id"]),
        )
    return jsonify(event_view({**row, "status": "cancelled"}))
