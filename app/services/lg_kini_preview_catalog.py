"""Read the LG_KINI catalog without inferring quantities or allergen safety."""

from collections import defaultdict
from decimal import Decimal
from itertools import groupby
from math import isfinite
from urllib.parse import urlsplit

from flask import g, jsonify, request

from .lg_kini_preview_api import ScopeError, api, query_integer, session_required
from .lg_kini_preview_inventory import inventory_rows, quantity_grams
from .meal_reporting import kst_today


NAMES = {
    "energy_kcal": "열량_kcal", "protein_g": "단백질_g", "carbohydrate_g": "탄수화물_g",
    "fat_g": "지방_g", "sodium_mg": "나트륨_mg", "sugar_g": "당류_g",
}
COLD_STORAGE_TYPES = {"refrigerated", "frozen"}
SECTION_LABELS = {"재료 구분 제목", "인분 안내 제목"}
UNCONFIRMED_LINKS = ("연결 확인 필요", "기존 연결 확인 필요")


def nutrients(data):
    return {code: data.get(code, data.get(name)) for code, name in NAMES.items()}


def recipe_nutrition(data):
    basis_amount = data.get("기준량")
    basis_unit = data.get("기준단위")
    if (type(basis_amount) not in (int, float) or not isfinite(basis_amount)
            or basis_amount <= 0 or basis_unit not in ("serving", "g", "ml")):
        return {}
    return {
        code: {"amount": amount, "basis_amount": basis_amount, "basis_unit": basis_unit}
        for code, amount in nutrients(data).items()
        if type(amount) in (int, float) and isfinite(amount) and amount >= 0
    }


@api.get("/api/nutrition")
@session_required
def nutrition():
    target, name = request.args.get("ingredient_id"), request.args.get("food_name")
    if not (target or name):
        raise ScopeError("식재료 이름을 입력해 주세요.")
    row = g.db.execute(
        "SELECT name,nutrition FROM public.ingredients WHERE id=%s OR (%s::text IS NULL AND name=%s)",
        (target, target, name),
    ).fetchone()
    if not row:
        raise ScopeError("등록된 영양 정보가 없어요.", 404)
    data = row["nutrition"]
    amount, unit = data.get("기준량"), data.get("기준단위")
    basis = f"{amount} {unit}" if amount is not None and unit else "제공되지 않음"
    return jsonify(food_name=row["name"], **nutrients(data), serving_size=basis, source="LG_KINI")


def public_recipe(row):
    image = row["image_url"]
    if image and urlsplit(image).scheme != "https":
        image = None
    return {
        "external_id": row["id"], "name": row["name"], "image_url": image,
        "estimated_cook_time_minutes": row["estimated_cook_time_minutes"],
    }


@api.get("/api/data/catalog/recipes")
@session_required
def catalogue():
    offset = query_integer("offset", 0, 0, 100000)
    rows = g.db.execute(
        """SELECT id,name,image_url,estimated_cook_time_minutes FROM public.recipes
           ORDER BY name,id LIMIT 21 OFFSET %s""", (offset,),
    ).fetchall()
    return jsonify(items=[public_recipe(row) for row in rows[:20]], limit=20, has_more=len(rows) > 20)


@api.get("/api/data/catalog/recipes/<recipe_id>")
@session_required
def recipe_details(recipe_id):
    row = g.db.execute(
        """SELECT id,name,image_url,estimated_cook_time_minutes,nutrition,ingredients_text,cooking_steps
           FROM public.recipes WHERE id=%s""", (recipe_id,),
    ).fetchone()
    if not row:
        raise ScopeError("레시피를 찾을 수 없어요.", 404)
    steps = []
    for entry in row["cooking_steps"] or []:
        step = entry if isinstance(entry, str) else entry.get("설명") if isinstance(entry, dict) else None
        if isinstance(step, str) and step.strip():
            steps.append(step)
    item = {**public_recipe(row), "nutrition": recipe_nutrition(row["nutrition"]), "steps": steps,
            "ingredients_text": row["ingredients_text"] or "원문 재료 정보 없음"}
    return jsonify(item=item, cooking_available=False)


def grams_from_unit(quantity, unit):
    factor = {"g": 1, "kg": 1000}.get(unit or "")
    return quantity * factor if quantity is not None and factor is not None else None


def recipe_stock():
    available = defaultdict(Decimal)
    unknown_weight = set()
    today = kst_today()
    for row in inventory_rows():
        if row["storage_type"] not in COLD_STORAGE_TYPES or (row["expires_on"] and row["expires_on"] < today):
            continue
        ingredient_id = row["ingredient_id"]
        grams = grams_from_unit(row["quantity"], row["unit"])
        if grams is None and row["weight_info"]["status"] == "exact":
            grams = Decimal(str(quantity_grams(row)))
        if grams is None:
            unknown_weight.add(ingredient_id)
        else:
            available[ingredient_id] += grams
    return available, unknown_weight


def match_recipe_stock(lines, available, unknown_weight):
    needed = defaultdict(Decimal)
    labels = {}
    unknown_amount = set()
    unverified = []
    for line in lines:
        status, storage = line["mapping_status"], line["storage_type"]
        if status in SECTION_LABELS:
            continue
        label = line["ingredient_label"] or "이름 미확인 재료"
        if status in UNCONFIRMED_LINKS or storage not in COLD_STORAGE_TYPES | {"ambient"}:
            unverified.append(f"{label} 식자재 정보 확인 필요")
            continue
        if storage == "ambient":
            continue
        ingredient_id = line["ingredient_id"]
        labels[ingredient_id] = label
        amount = line["quantity_g"]
        if amount is None:
            amount = grams_from_unit(line["quantity"], line["unit"])
        if amount:
            needed[ingredient_id] += amount
        else:
            unknown_amount.add(ingredient_id)

    matched, missing = [], []
    for ingredient_id, label in labels.items():
        if ingredient_id in unknown_amount:
            unverified.append(f"{label} 필요량 확인 필요")
            continue
        amount = needed[ingredient_id]
        stock = available.get(ingredient_id, 0)
        if stock >= amount:
            matched.append({"name": label, "needed_g": float(amount)})
        elif ingredient_id in unknown_weight:
            unverified.append(f"{label} 재고 중량 확인 필요")
        else:
            missing.append({"name": label, "missing_g": float(amount - stock), "available_g": float(stock)})
    return {"matched": matched, "missing": missing, "unverified": list(dict.fromkeys(unverified))}


@api.get("/api/data/inventory/recipes")
@session_required
def inventory_recipes():
    available, unknown_weight = recipe_stock()
    ids = available.keys() | unknown_weight
    if not ids:
        return jsonify(catalog_available=True, ready=[], needs_review=[])
    lines = g.db.execute(
        """SELECT r.id,r.name,r.image_url,r.estimated_cook_time_minutes,i.ingredient_id,
                  coalesce(c.name,i.ingredient_name,i.original_text) AS ingredient_label,
                  c.storage_type,i.mapping_status,i.quantity_g,i.quantity,i.unit
           FROM public.recipes r
           JOIN public.recipe_ingredients i ON i.recipe_id=r.id
           LEFT JOIN public.ingredients c ON c.id=i.ingredient_id
           WHERE EXISTS (
               SELECT 1 FROM public.recipe_ingredients m WHERE m.recipe_id=r.id AND m.ingredient_id=ANY(%s)
                 AND m.mapping_status IS DISTINCT FROM %s AND m.mapping_status IS DISTINCT FROM %s
           ) ORDER BY r.name,r.id,i.line_no""",
        (list(ids), *UNCONFIRMED_LINKS),
    )
    ready, needs_review = [], []
    for _, group in groupby(lines, key=lambda line: line["id"]):
        recipe_lines = list(group)
        match = match_recipe_stock(recipe_lines, available, unknown_weight)
        target = needs_review if match["missing"] or match["unverified"] else ready
        target.append({**public_recipe(recipe_lines[0]), **match})
    ready.sort(key=lambda item: -len(item["matched"]))
    needs_review.sort(key=lambda item: (len(item["missing"]) + len(item["unverified"]), -len(item["matched"])))
    return jsonify(catalog_available=True, ready=ready[:6], needs_review=needs_review[:12 - min(len(ready), 6)])
