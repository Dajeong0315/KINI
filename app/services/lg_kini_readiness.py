"""Read-only review of requirements 19/20. Never manufactures missing facts."""
from datetime import date
import re

from flask import jsonify, request

from .lg_kini_api import api, scoped
from .lg_kini_repository import number, nutrients, recipe_ingredient_ids
from .lg_kini_recommendations import verified_grams, fiber_from_ingredients
from .meal_reporting import kst_today

UNREVIEWED = {'연결 확인 필요', '기존 연결 확인 필요', 'unreviewed', 'pending'}


def inventory_readiness(stock, ingredients, *, today=None):
    today = today or kst_today()
    rows = []
    for item in stock:
        gaps = []
        if number(item.get('quantity')) is None or item['quantity'] <= 0:
            gaps.append('positive_quantity_required')
        if item.get('ingredient_id') not in ingredients:
            gaps.append('ingredient_mapping_missing')
        grams = verified_grams(item)
        if grams is None or grams <= 0:
            gaps.append('verified_grams_missing')
        try:
            expiry = date.fromisoformat(str(item.get('expires_on')))
            if expiry < today:
                gaps.append('expired')
        except ValueError:
            gaps.append('expiry_missing_or_invalid')
        if not item.get('unit'):
            gaps.append('unit_missing')
        rows.append({'inventory_id':item['id'], 'name':item['name'],
                     'ingredient_id':item.get('ingredient_id'), 'quantity':item.get('quantity'),
                     'unit':item.get('unit'), 'verified_grams':grams,
                     'expires_on':str(item['expires_on']) if item.get('expires_on') else None,
                     'ready':not gaps, 'gaps':gaps})
    ready = [r for r in rows if r['ready']]
    return {'rows':rows, 'total_rows':len(rows), 'ready_rows':len(ready),
            'ready_ingredient_types':len({r['ingredient_id'] for r in ready})}


def recipe_readiness(recipe, ingredients):
    gaps, lines, proposals = [], [], []
    if not recipe.get('servings'):
        gaps.append('recipe_total_servings_missing')
        explicit = {float(v) for v in re.findall(r'(?<![\d.])(\d+(?:\.\d+)?)\s*인분', recipe.get('ingredients_text') or '')}
        if len(explicit) == 1 and 0 < next(iter(explicit)) <= 100:
            proposals.append({'field':'servings','value':next(iter(explicit)),
                              'evidence':recipe['ingredients_text'], 'review_required':True})
    if not recipe['ingredients']:
        gaps.append('ingredient_lines_missing')
    for index, line in enumerate(recipe['ingredients'], 1):
        missing = []
        row = ingredients.get(line.get('ingredient_id'))
        if not row:
            missing.append('ingredient_mapping_missing')
        if line.get('mapping_status') in UNREVIEWED:
            missing.append('ingredient_mapping_unreviewed')
        if number(line.get('quantity_g')) is None:
            missing.append('ingredient_grams_missing')
            # Exact metric conversion is only a review proposal, never a DB update.
            factor = {'g':1, 'kg':1000, 'mg':0.001}.get(line.get('unit'))
            quantity = number(line.get('quantity'))
            if factor is not None and quantity is not None:
                proposals.append({'line_no':index,'field':'quantity_g','value':quantity*factor,
                                  'evidence':{'quantity':quantity,'unit':line['unit'],
                                              'original_text':line.get('original_text')},'review_required':True})
        if row:
            facts, basis, unit = nutrients(row['nutrition'])
            if not basis or unit != 'g':
                missing.append('ingredient_nutrition_gram_basis_missing')
            if facts['fiber_g'] is None:
                missing.append('ingredient_fiber_missing')
        gaps.extend(missing)
        lines.append({'line_no':index,'name':line.get('name'),'ingredient_id':line.get('ingredient_id'),
                      'gaps':missing})
    basis = recipe['nutrition_basis']
    if not basis.get('amount') or basis.get('unit') != 'serving':
        gaps.append('recipe_nutrition_serving_basis_missing')
    fiber = fiber_from_ingredients(recipe, ingredients)
    return {'recipe_id':recipe['id'],'name':recipe['name'],'fiber_per_serving':fiber,
            'fiber_calculable':fiber is not None,'conversion_complete':not gaps,
            'gaps':sorted(set(gaps)),'ingredients':lines,'review_proposals':proposals}


@api.get('/api/data-quality/readiness')
@scoped
def readiness(repo, account):
    if set(request.args) - {'household_id','recipe_id'}:
        raise ValueError()
    ids = request.args.getlist('recipe_id')
    if len(ids) > 20 or len(set(ids)) != len(ids):
        raise ValueError()
    recipes = repo.recipes(ids=ids)
    ingredient_ids = recipe_ingredient_ids(recipes).union(repo.inventory_ingredient_ids())
    ingredients = repo.ingredients(include_images=False, ids=sorted(ingredient_ids))
    stock = repo.inventory(ingredient_catalog=ingredients)
    wanted = set(ids)
    selected = [r for r in recipes if r['id'] in wanted] if ids else []
    if len(selected) != len(wanted):
        raise ValueError('현재 활성 릴리스의 레시피를 선택해 주세요.')
    return jsonify(household_id=repo.account_id, as_of=str(kst_today()), read_only=True,
                   inventory=inventory_readiness(stock, ingredients),
                   recipes=[recipe_readiness(r,ingredients) for r in selected],
                   recipe_selection_required=not bool(ids),
                   data_update_status='menu_and_actual_replenishment_scope_required')
