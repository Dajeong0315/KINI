"""Read the LG_KINI catalog without inferring quantities or allergen safety."""

from urllib.parse import urlsplit

from flask import g, jsonify, request

from .lg_kini_preview_api import ScopeError, api, assert_account, member_rows, query_integer, session_required, uuid_value
from .lg_kini_preview_inventory import inventory_rows


NAMES = {
    "energy_kcal": "열량_kcal", "protein_g": "단백질_g", "carbohydrate_g": "탄수화물_g",
    "fat_g": "지방_g", "sodium_mg": "나트륨_mg", "sugar_g": "당류_g",
}


def nutrients(data):
    return {code: data.get(code, data.get(name)) for code, name in NAMES.items()}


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
    item = {**public_recipe(row), "nutrition": nutrients(row["nutrition"]), "steps": steps,
            "ingredients_text": row["ingredients_text"] or "원문 재료 정보 없음"}
    return jsonify(item=item, cooking_available=False)


@api.get("/api/data/inventory/recipes")
@session_required
def inventory_recipes():
    ids = {row["ingredient_id"] for row in inventory_rows() if row["ingredient_id"]}
    if not ids:
        return jsonify(catalog_available=True, ready=[], needs_review=[])
    rows = g.db.execute(
        """SELECT id,name,image_url,estimated_cook_time_minutes FROM public.recipes
           WHERE EXISTS (
             SELECT 1 FROM public.recipe_ingredients i WHERE i.recipe_id=recipes.id AND i.ingredient_id=ANY(%s)
           ) ORDER BY name,id LIMIT 12""",
        (list(ids),),
    ).fetchall()
    return jsonify(catalog_available=True, ready=[], needs_review=[{
        **public_recipe(row), "matched": [], "missing": [], "unverified": ["재료 분량과 알레르기 조건 확인 필요"],
    } for row in rows])


@api.post("/api/recommendations")
@session_required
def recommendations():
    body = request.get_json(silent=True) or {}
    if not isinstance(body, dict):
        raise ScopeError("추천 조건을 확인해 주세요.")
    assert_account(body.get("household_id"))
    family = {str(row["id"]): row for row in member_rows()}
    participants = body.get("participant_ids", [])
    if not isinstance(participants, list) or not 1 <= len(participants) <= 8:
        raise ScopeError("이 가구의 식사 대상을 선택해 주세요.")
    ids = {uuid_value(value) for value in participants}
    if len(ids) != len(participants) or not ids.issubset(family):
        raise ScopeError("이 가구의 식사 대상을 선택해 주세요.")
    if any(family[value]["allergy_status"] == "unknown" for value in ids):
        reason = "선택한 가족의 알레르기 확인이 필요해요."
    else:
        reason = "LG_KINI의 조리 시간·분량과 알레르기 검증 근거를 확인한 뒤 맞춤 추천을 제공할 수 있어요."
    return jsonify(status="no_safe_recommendation", recommendations=[], excluded=[], message=reason)
