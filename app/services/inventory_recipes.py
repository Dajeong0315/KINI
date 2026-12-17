"""Match published recipe quantities to a household's usable inventory."""

from collections import defaultdict
from datetime import date
from decimal import Decimal
import re
import unicodedata

from .freshness import assess_inventory
from .ingredient_normalization import is_reviewed_alias, normalize_text
from .meal_reporting import kst_today
from .recipe_meal_roles import menu_role


INGREDIENT_WEIGHT = re.compile(
    r'(?P<name>[^\d()\[\]{}:,+/]+?)\s*(?P<paren>\(\s*)?'
    r'(?P<amount>[0-9]{1,7}(?:\.[0-9]{1,6})?)\s*(?P<unit>kg|g)\s*(?(paren)\))',
    re.IGNORECASE,
)
COLD_STORAGE_TYPES = {"refrigerated", "frozen"}
SECTION_LABELS = {"재료 구분 제목", "인분 안내 제목"}
UNCONFIRMED_LINKS = ("연결 확인 필요", "기존 연결 확인 필요")


def is_inventory_dessert(name, category=None):
    """Defer sweets in inventory lists without changing personalized meal ranking."""
    role = menu_role(category or '기타', name)
    if role == 'dessert':
        return True
    # Some bakeries list pound cakes as bread. Keep savory breads in place.
    return role in {'bread', 'other'} and any(word in name for word in (
        '파운드', '구겔호프', '브라우니', '비스코티', '마카롱', '쇼콜라', '칙촉',
        '카라멜', '캐러멜', '케잌', '다쿠아즈', '스콘', '티라미수', '도너츠', '만주', '만쥬',
    ))


def inventory_review_key(item, category=None):
    """Prefer meals, then fewer gaps, then more usable ingredients."""
    return (is_inventory_dessert(item['name'], category or item.get('category')),
            len(item['missing']) + len(item['unverified']), -len(item['matched']))


def grams_from_unit(quantity, unit):
    factor = {"g": 1, "kg": 1000}.get(unit)
    return Decimal(str(quantity)) * factor if quantity is not None and factor is not None else None


def match_catalog_recipe_stock(lines, available, unknown_weight, *, scale=Decimal(1)):
    needed = defaultdict(Decimal)
    cold = {}
    ambient = []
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
            ambient.append(label)
            continue
        ingredient_id = line["ingredient_id"]
        cold[ingredient_id] = (label, storage)
        amount = line["quantity_g"]
        if amount is not None:
            amount = Decimal(str(amount))
        else:
            amount = grams_from_unit(line["quantity"], line["unit"])
        if amount and scale is not None:
            needed[ingredient_id] += amount * scale
        else:
            unknown_amount.add(ingredient_id)

    matched, missing = [], []
    for ingredient_id, (label, storage) in cold.items():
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
            missing.append({"name": label, "storage_type": storage, "missing_g": float(amount - stock),
                            "available_g": float(stock)})
    return {"matched": matched, "missing": missing, "ambient": list(dict.fromkeys(ambient)),
            "unverified": list(dict.fromkeys(unverified))}


def _name_index(db):
    spellings = defaultdict(set)
    known = {}
    for row in db.execute('''SELECT i.id, i.name, i.canonical_name, i.source_type AS ingredient_source,
            a.alias, a.normalized_alias, a.source_type, a.confidence
        FROM ingredients i LEFT JOIN ingredient_aliases a ON a.ingredient_id=i.id WHERE i.active=TRUE'''):
        canonical = row['canonical_name'] or row['name']
        reviewed = is_reviewed_alias(row)
        for label, trusted in ((row['name'], True), (canonical, True),
                               (row['alias'], reviewed), (row['normalized_alias'], reviewed)):
            if not label:
                continue
            name = normalize_text(label)
            if not name:
                continue
            spellings[name].add(row['id'])
            if trusted and row['ingredient_source'] != 'unknown':
                known[name] = (row['id'], canonical)
    return {name: ingredient for name, ingredient in known.items() if len(spellings[name]) == 1}


def _available_grams(db, household_id, today):
    guideline_order = 'id' if getattr(db, 'is_postgres', False) else 'rowid'
    guidelines = {row['ingredient_id']: dict(row) for row in db.execute(f'''
        SELECT * FROM ingredient_storage_guidelines
        WHERE ingredient_id IN (SELECT ingredient_id FROM inventory_items WHERE household_id=? AND quantity_g>0)
        ORDER BY {guideline_order}
    ''', (household_id,))}
    available = defaultdict(Decimal)
    for row in db.execute('''SELECT x.*, i.is_composite, i.requires_label_check
        FROM inventory_items x JOIN ingredients i ON i.id=x.ingredient_id
        WHERE x.household_id=? AND i.active=TRUE AND x.quantity_g>0''', (household_id,)):
        if (row['is_composite'] or row['requires_label_check']) and not row['label_confirmed']:
            continue
        if row['expiry_date']:
            try:
                if date.fromisoformat(row['expiry_date']) < today:
                    continue
            except (TypeError, ValueError):
                continue
        ingredient_id = row['ingredient_id']
        if assess_inventory(dict(row), today, guidelines.get(ingredient_id))['usable']:
            available[ingredient_id] += Decimal(str(row['quantity_g']))
    return available


def _match_recipe(row, name_index, stock):
    required = defaultdict(Decimal)
    labels = {}
    unverified = []
    text = unicodedata.normalize('NFKC', row['ingredients_text'])
    for part in re.split(r'[,;\n]+', text):
        part = part.strip()
        if not part:
            continue
        weight = INGREDIENT_WEIGHT.fullmatch(part)
        if not weight or not (amount := Decimal(weight['amount'])):
            unverified.append(part)
            continue
        name = weight['name'].strip()
        normalized = normalize_text(name)
        ingredient_id, label = name_index.get(normalized, (None, name))
        key = ingredient_id if ingredient_id is not None else normalized
        required[key] += amount * (1000 if weight['unit'].lower() == 'kg' else 1)
        labels[key] = label

    matched = []
    missing = []
    for key, needed in required.items():
        available = stock.get(key, 0)
        if available >= needed:
            matched.append({'name': labels[key], 'needed_g': float(needed)})
        else:
            missing.append({'name': labels[key], 'missing_g': float(needed - available), 'available_g': float(available)})
    if not matched and not any(item['available_g'] for item in missing):
        return None
    return {'external_id': row['external_id'], 'name': row['name'], 'matched': matched,
            'missing': missing, 'unverified': unverified}


def recipes_from_inventory(db, catalog, household_id):
    release_id, rows = catalog.recipe_ingredient_texts(db)
    result = {'catalog_available': release_id is not None, 'ready': [], 'needs_review': []}
    if not rows:
        return result
    stock = _available_grams(db, household_id, kst_today())
    if not stock:
        return result
    names = _name_index(db)
    for row in rows:
        match = _match_recipe(row, names, stock)
        if match:
            category = 'needs_review' if match['missing'] or match['unverified'] else 'ready'
            result[category].append(match)
    result['ready'].sort(key=lambda match: (is_inventory_dessert(match['name']), -len(match['matched']),
                                            match['name'], match['external_id']))
    result['needs_review'].sort(key=lambda match: (inventory_review_key(match), match['name'], match['external_id']))
    result['ready'] = result['ready'][:6]
    result['needs_review'] = result['needs_review'][:3]
    shown = result['ready'] + result['needs_review']
    images = catalog.recipe_images(db, release_id, [item['external_id'] for item in shown])
    for item in shown:
        item['image_url'] = images.get(item['external_id'])
    return result
