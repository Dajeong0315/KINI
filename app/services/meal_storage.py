"""Canonical meals.items storage. API presentation may carry additional context."""
from .lg_kini_repository import WEEK_NUTRIENTS, obj, number
import json
import os


def items_json(items, *, existing=()):
    value = stored_items(items) if os.getenv('KINI_PRIVATE_STORAGE_VERSION') in {'compact_v1','compact_v2'} else items
    # Existing rows are already in the storage format, including their original nutrition basis.
    return json.dumps([*existing, *value], ensure_ascii=False, allow_nan=False)


def stored_items(items):
    result = []
    for item in items:
        nutrition = {}
        for key in WEEK_NUTRIENTS:
            fact = obj(item.get('nutrition')).get(key)
            if key == 'fiber_g' and fact is None:
                fact = obj(item.get('additional_nutrition')).get(key)
            fact = obj(fact)
            amount = number(fact.get('amount')) if fact.get('status') == 'calculated' else None
            nutrition[key] = {'amount': amount, 'status': 'calculated' if amount is not None else 'UNKNOWN'}
        lines = []
        for line in item.get('ingredients', []):
            line = obj(line)
            allocated = number(line.get('allocated_quantity', line.get('allocated_quantity_g', line.get('quantity_g'))))
            consumed = number(line.get('consumed_quantity', line.get('consumed_quantity_g', line.get('consumed_g'))))
            if consumed is None and not any(k in line for k in ('consumed_quantity','consumed_quantity_g','consumed_g')):
                consumed = allocated
            unit = line.get('unit') if 'allocated_quantity' in line else ('g' if 'quantity_g' in line else line.get('unit'))
            lines.append({'ingredient_id':line.get('ingredient_id'), 'name':line.get('name'),
                          'unit':unit or ('g' if allocated is not None else None),
                          'allocated_quantity':allocated, 'consumed_quantity':consumed})
        cooking = item.get('cooking_session_id')
        result.append({'name':item['name'], 'quantity':item['quantity'],
                       'entry_type':item.get('entry_type') or ('RECOMMENDED_COOKING' if cooking else 'DIRECT_RECORDED_MEAL'),
                       'cooking_session_id':cooking,
                       'recipe_id':item.get('recipe_id') or obj(item.get('recipe_ref')).get('id'),
                       'nutrition':nutrition, 'ingredients':lines})
    return result
