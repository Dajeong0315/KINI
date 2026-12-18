"""Read published food nutrition and scale it using each member's intake."""

from decimal import Decimal, ROUND_HALF_UP

from .lg_kini_repository import nutrients, obj
from .meal_reporting import NUTRIENTS


METRICS = (*NUTRIENTS, "sugar_g", "fiber_g")
FOOD_SOURCES = ("mfds_food_csv", "mfds_nutrition")
MENU_ALIASES = {"돈까스": "돈가스", "자장면": "짜장면"}
FOOD_ROWS = """
    SELECT f.*, a.source_code, POSITION(%s IN lower(replace(f.name, ' ', ''))) AS match_position
    FROM public.foods f
    JOIN sources.active_data_releases a ON a.release_id=f.release_id
    JOIN sources.releases r ON r.id=a.release_id AND r.source_code=a.source_code
    JOIN sources.registry s ON s.code=a.source_code
    WHERE a.source_code=ANY(%s) AND r.status='published' AND s.rights_status='approved'
      AND f.basis_unit IN ('g', 'ml') AND f.energy_kcal IS NOT NULL
      AND POSITION(%s IN lower(replace(f.name, ' ', '')))>0
"""


def menu_key(name):
    key = name.strip().lower().replace(" ", "")
    return MENU_ALIASES.get(key, key)


def food_view(row):
    basis_amount, basis_unit = float(row["basis_amount"]), row["basis_unit"]
    facts, amount, unit = nutrients(row.get("nutrition"), basis_amount=basis_amount, basis_unit=basis_unit)
    if (amount, unit) != (basis_amount, basis_unit):
        facts = {}
    return {
        "food_id": row["external_id"], "release_id": str(row["release_id"]),
        "name": row["name"], "category": row["category"], "source": row["source_code"],
        "basis_amount": basis_amount, "basis_unit": basis_unit,
        **({"basis_estimated": True} if obj(row.get("nutrition")).get("basis_estimate") == "100ml_as_100g" else {}),
        "nutrition": {
            key: float(row[key]) if row.get(key) is not None else facts.get(key) for key in METRICS
        },
    }


def food_options(db, menu, *, ingredient=False, ingredient_category=None):
    term = menu_key(menu)
    # Ingredient identity must be an entire catalog name component. A dish
    # containing the word 새우 (e.g. 새우전) is not nutrition for raw shrimp.
    if ingredient and not ingredient_category:return []
    identity = (" AND %s=split_part(split_part(lower(replace(f.name,' ','')), '_',1), ',',1) "
                " AND replace(f.category,' ','')=replace(%s,' ','') "
                " AND (f.nutrition->>'basis_estimate') IS NULL ") if ingredient else ''
    params=(term,list(FOOD_SOURCES),term,*((term,ingredient_category) if ingredient else ()),term)
    rows = db.execute(FOOD_ROWS + identity + """
        ORDER BY (lower(replace(f.name,' ',''))=%s) DESC, f.basis_unit='g' DESC,
                 match_position, length(f.name), f.name,
                 (f.nutrition->>'basis_estimate') IS NOT NULL, f.external_id, f.release_id
        LIMIT 6
    """, params).fetchall()
    return [food_view(row) for row in rows]


def calculate_intake(food, amount, source):
    ratio = Decimal(str(amount)) / Decimal(str(food["basis_amount"]))
    totals = {
        key: float((Decimal(str(value)) * ratio).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
        if value is not None else None
        for key, value in food["nutrition"].items()
    }
    return {"amount": amount, "unit": food["basis_unit"], "source": source, "nutrition": totals}
