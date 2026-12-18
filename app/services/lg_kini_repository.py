"""LG_KINI's 2026-12-03 contract. No migrations, seed, or implicit writes.

Account, member and meal IDs are opaque text. Other private resources such as
inventory lots accept canonical I IDs or original UUIDs; cooking sessions use UUIDs.
Private reads are account scoped.
"""
from .recipe_cuisine import cuisine_terms
from .unit_conversion import inventory_select
from collections import Counter, defaultdict
from datetime import date, timedelta
from decimal import Decimal
import json
import math
import os
from typing import Annotated
from uuid import UUID, uuid4
from .private_nonces import server_nonce, runtime_key
from .private_ids import private_id, new_private_id, recommendation_id, uuid_id, inventory_item_id, new_resource_id, canonical_private_storage

from pydantic import BeforeValidator

from .lg_kini_ids import entity_id
from .meal_reporting import kst_today
from .recommendation_context import WEEK_NUTRIENTS, REGULAR_MEALS, valid_number

CONTRACT = 'lg_kini_v2'
EntityID = Annotated[str, BeforeValidator(entity_id)]
INGREDIENT_FIELDS = 'id,name,category,nutrition,details,storage_type'
RECIPE_RELEASE_SQL = '''SELECT a.release_id,a.cache_version,s.rights_status,r.status
    FROM sources.active_data_releases a JOIN sources.registry s ON s.code=a.source_code
    JOIN sources.releases r ON r.id=a.release_id AND r.source_code=a.source_code
    WHERE a.source_code=? AND a.release_status='published' '''
_INVENTORY_SELECT = '''SELECT i.*, c.id AS catalog_id,
    c.name AS catalog_name,c.category AS catalog_category,c.details AS catalog_details,
    c.storage_type AS catalog_storage_type,c.image_url AS catalog_image_url{extra}{mass}
    FROM kini_private.inventory_items i
    LEFT JOIN public.ingredients c ON c.id=i.ingredient_id
    WHERE i.account_id=? AND i.quantity>0 ORDER BY i.id'''
INVENTORY_CATALOG_SQL = _INVENTORY_SELECT.replace('{extra}', '')
INVENTORY_DISPLAY_SQL = _INVENTORY_SELECT.replace('{extra}', ',c.nutrition AS catalog_nutrition')
_STOCK_SQL = 'SELECT i.*{mass} FROM kini_private.inventory_items i WHERE i.account_id=? AND i.quantity>0 ORDER BY i.id'
_RANKING_STOCK_SQL = '''SELECT i.id,i.ingredient_id,i.name,i.quantity,i.unit,i.weight_info,i.received_at,i.expires_on,
    c.id AS catalog_id,c.details->>'storage_class' AS catalog_storage_class{mass} FROM kini_private.inventory_items i
    LEFT JOIN public.ingredients c ON c.id=i.ingredient_id
    WHERE i.account_id=? AND i.quantity>0 ORDER BY i.id'''
_CUISINE_SQL = """SELECT EXISTS(SELECT 1 FROM information_schema.columns
    WHERE table_schema='public' AND table_name='recipes' AND column_name='cuisine') AS available"""
RANKING_FIELDS = 'id,name,category,nutrition,storage_type'
# The shortlist needs a label reminder, not the full product metadata.
PREVIEW_FIELDS = RANKING_FIELDS + """, (CAST(details->>'compound' AS TEXT) IN ('true','1')
    OR details->>'component_ingredient_ids' IS NOT NULL
    OR details->>'reviewed_product_composition' IS NOT NULL) AS label_check"""

PUBLIC_RECIPE_SOURCES = frozenset({'mfds_recipe', '10000recipe'})
MANRE_CANDIDATE_LIMIT = 80
INVENTORY_SCAN_LIMIT = 1200
INVENTORY_EXTRA_MEALS = 20
NUTRIENT_KEYS = {'energy_kcal':'열량_kcal', 'protein_g':'단백질_g',
    'carbohydrate_g':'탄수화물_g', 'fat_g':'지방_g', 'sodium_mg':'나트륨_mg',
    'sugar_g':'당류_g', 'fiber_g':'식이섬유_g'}
MEAL_FEEDBACK_CHOICES = {
    'taste': ('good', 'okay', 'bad', 'skipped'),
    'salt': ('bland', 'balanced', 'salty'),
    'difficulty': ('easy', 'normal', 'hard'),
}


def enabled():
    return os.getenv('KINI_DB_CONTRACT') == CONTRACT


def recipe_source():
    source = os.getenv('KINI_RECIPE_SOURCE', '10000recipe').strip()
    if source not in PUBLIC_RECIPE_SOURCES:
        raise ValueError('지원하는 레시피 출처를 설정해 주세요.')
    return source


def recipe_name_pattern(term):
    return '%' + term.replace('!', '!!').replace('%', '!%').replace('_', '!_') + '%'


def uid(value):
    return private_id(value)


def obj(value, kind=dict):
    if isinstance(value, str):
        value = json.loads(value)
    return value if isinstance(value, kind) else kind()


def number(value):
    return float(value) if valid_number(value) else None


def nutrients(payload, *, basis_amount=None, basis_unit=None):
    """One basis only. A missing nutrient remains None, including dietary fiber."""
    payload = obj(payload)
    result={}; conflicts=set()
    for key,local in NUTRIENT_KEYS.items():
        aliases=(local,key,'dietary_fiber_g') if key=='fiber_g' else (local,key)
        present=[payload[k] for k in aliases if payload.get(k) is not None]
        values={number(v) for v in present if number(v) is not None}
        if any(number(v) is None for v in present) or len(values)>1: conflicts.add(key)
        result[key]=next(iter(values)) if len(values)==1 and key not in conflicts else None
    # Published detailed facts may be on a different basis; never mix them.
    basis=number(payload.get('기준량',payload.get('basis_amount',basis_amount)))
    unit=payload.get('기준단위',payload.get('basis_unit',basis_unit))
    for fact in obj(payload.get('세부영양'), list):
        if (isinstance(fact, dict) and fact.get('code') in result and
                fact.get('basis_unit') == unit and number(fact.get('basis_amount')) == basis):
            key = fact['code']
            if result[key] is None and key not in conflicts: result[key] = number(fact.get('amount'))
    return result, basis, unit


def profile(row, *, include_feature_consents=False):
    from .member_tastes import taste_view
    raw = dict(row)
    physical, preferences, targets = obj(raw.get('profile')), obj(raw.get('preferences')), obj(raw.get('nutrition_targets'))
    result = {'id':entity_id(raw['id']), 'household_id':entity_id(raw['account_id']),
        'name':raw['name'], 'age':raw['age'], 'allergy_status':raw['allergy_status'],
        'allergies':obj(raw.get('allergies'), list), **taste_view(preferences),
        'preferences':obj(preferences.get('food'), list) or [
            {'kind':kind,'value':value}
            for kind,key in (('like','likes'),('dislike','dislikes'))
            for value in obj(preferences.get('food_preferences')).get(key, [])],
        'constraints':obj(preferences.get('health_constraints'), list), 'targets':{}, 'target_sources':{}}
    usual = physical.get('habitual_servings')
    result['habitual_servings'] = 1.0 if usual is None else number(usual)
    result['dislikes']=[p['value'] for p in result['preferences'] if isinstance(p,dict) and p.get('kind')=='dislike' and isinstance(p.get('value'),str)]
    for key in ('height_cm','weight_kg','activity_level','reference_sex'):
        result[key] = physical.get('sex', physical.get('reference_sex')) if key=='reference_sex' else physical.get(key)
    result['health_status'] = raw.get('health_status', 'unknown')
    result['health_conditions'] = obj(raw.get('health_conditions'), list)
    result['diet_goal'] = raw.get('diet_goal')
    if include_feature_consents:
        from .feature_consents import states
        result['feature_consents'] = states(physical)
    if raw.get('diet_goal') and not any(p.get('kind')=='nutrition_goal' for p in result['preferences']):
        result['preferences'].append({'kind':'nutrition_goal','value':raw['diet_goal']})
    for raw_key, fact in targets.items():
        key = 'fiber_g' if raw_key == 'dietary_fiber_g' else raw_key
        if key not in WEEK_NUTRIENTS: continue
        value = number(fact.get('amount')) if isinstance(fact, dict) else number(fact)
        if value is not None:
            result['targets'][key] = value
            result['target_sources'][key] = fact.get('source',fact.get('source_type','configured')) if isinstance(fact,dict) else 'configured'
    return result


def recipe(row, version, source='mfds_recipe'):
    from .recipe_portions import display_fields
    row = dict(row)
    nutrition, basis, unit = nutrients(row.get('nutrition'))
    cooking, lines = obj(row.get('cooking')), obj(row.get('ingredients'), list)
    if '_search_ingredients' in row:
        # A fixed public projection, not estimated quantities or new mappings.
        keys=('항목유형','이름','원문','식자재ID','중량_g','수량','단위','연결상태','계량상태')
        lines=[]
        for values in obj(row['_search_ingredients'],list):
            line=dict(zip(keys,values[1:],strict=True))
            if not values[0]: line.pop('항목유형')
            lines.append(line)
    steps = obj(row.get('cooking_steps'), list) or obj(cooking.get('조리단계'), list)
    steps = [s if isinstance(s,str) else s.get('설명','') for s in steps if isinstance(s,(str,dict))]
    explicit, estimate = row.get('cook_time_minutes'), row.get('estimated_cook_time_minutes')
    if estimate is None: estimate = cooking.get('조리시간_분')
    minutes = explicit if explicit is not None else estimate
    if type(minutes) is not int or not 0 < minutes <= 600: minutes = None
    ingredients = [];role_ingredients=[];source_role=None
    for line in lines:
        if not isinstance(line,dict): continue
        if '항목유형' in line:
            label=str(line.get('이름') or line.get('원문') or '')
            source_role=('garnish' if any(word in label for word in ('장식','고명','곁들임','가니시')) else
                'auxiliary' if any(word in label for word in ('소스','양념','부재료')) else
                'main' if '주재료' in label else None)
            continue
        ingredients.append({'ingredient_id':line.get('식자재ID'), 'name':line.get('이름'),
            'quantity_g':number(line.get('중량_g')), 'quantity':number(line.get('수량')),
            'unit':line.get('단위'), 'mapping_status':line.get('연결상태'), 'original_text':line.get('원문')})
        if source == '10000recipe':
            ingredients[-1]['quantity_status'] = line.get('계량상태')
        role_ingredients.append({**ingredients[-1],'source_role':source_role,'quantity_status':line.get('계량상태')})
    return {**({'_instructions_available': row['_instructions_available']} if '_instructions_available' in row else {}),
        **display_fields(row),'id':row['id'], 'external_id':row.get('external_id'), 'name':row['name'],
        'cuisine':row.get('cuisine'),
        'release_id':str(row['release_id']) if row.get('release_id') else None,
        'version':version, 'category':row.get('category'), 'servings':number(row.get('servings')),
        **({'catalog_source':source} if source != 'mfds_recipe' else {}),
        **({'nutrition_status':'estimated'} if source == '10000recipe' and obj(cooking.get('영양추정')).get('status') == 'estimated' else {}),
        'nutrition':nutrition, 'nutrition_basis':{'amount':basis,'unit':unit},
        'cook_time_minutes':minutes, 'cook_time_status':'published' if explicit is not None else 'estimated',
        'ingredients':ingredients,'role_ingredients':role_ingredients, 'ingredients_text':row.get('ingredients_text') or cooking.get('재료원문',''),
        'steps':[s for s in steps if s], 'image_url':row.get('image_url') or cooking.get('이미지')}


def recipe_summary(value):
    """List cards fetch ingredients/nutrition/steps through the detail endpoint."""
    fields = ('id', 'external_id', 'name', 'release_id', 'version', 'category',
              'servings', 'servings_status', 'estimated_weight_per_serving_g',
              'weight_estimate_status', 'weight_estimate_confidence',
              'weight_estimate_basis', 'catalog_source', 'nutrition_status',
              'cook_time_minutes', 'cook_time_status', 'image_url')
    return {key: value[key] for key in fields if key in value}


def recipe_ingredient_ids(recipes):
    return {line['ingredient_id'] for recipe in recipes for line in recipe['ingredients']
            if line['ingredient_id']}


def recipe_fields(summary, postgres, search=False, cuisine=True):
    if search and postgres:
        # Evaluate the complete release without transferring recipe instructions,
        # source excerpts or large provenance JSON for every row. Ingredients
        # retain their original roles, weights and mapping status for all gates.
        fields = '''id,external_id,name,release_id,category,{cuisine}servings,nutrition,ingredients_text,
            (SELECT jsonb_agg(jsonb_build_array(jsonb_exists(line,'항목유형'),
                line->'항목유형',line->'이름',line->'원문',line->'식자재ID',line->'중량_g',
                line->'수량',line->'단위',line->'연결상태',line->'계량상태') ORDER BY pos)
             FROM jsonb_array_elements(COALESCE(ingredients,'[]'::jsonb))
                WITH ORDINALITY AS item(line,pos) WHERE jsonb_typeof(line)='object') AS _search_ingredients,
            estimated_cook_time_minutes,image_url,
            EXISTS (SELECT 1 FROM jsonb_array_elements(
                CASE WHEN jsonb_array_length(COALESCE(NULLIF(cooking_steps,'null'::jsonb),'[]'::jsonb)) > 0
                     THEN cooking_steps ELSE COALESCE(NULLIF(cooking->'조리단계','null'::jsonb),'[]'::jsonb) END
                ) AS step WHERE COALESCE(CASE WHEN jsonb_typeof(step)='string' THEN step #>> '{}'
                    WHEN jsonb_typeof(step)='object' THEN step->>'설명' END,'') <> '') AS _instructions_available,
            jsonb_build_object('인분추정',jsonb_build_object('status',cooking#>'{인분추정,status}'),
                '중량추정',jsonb_build_object('status',cooking#>'{중량추정,status}',
                    'per_serving_g',cooking#>'{중량추정,per_serving_g}',
                    'confidence',cooking#>'{중량추정,confidence}','basis',cooking#>'{중량추정,basis}'),
                '인분검토필요',cooking->'인분검토필요',
                '영양추정',jsonb_build_object('status',cooking#>'{영양추정,status}'),
                '조리시간_분',cooking->'조리시간_분',
                '이미지',cooking->'이미지') AS cooking'''
        return fields.replace('{cuisine}', 'cuisine,' if cuisine else '')
    if not (summary and postgres):
        return 'recipes.*'
    fields = '''id,external_id,name,release_id,category,{cuisine}servings,
        (to_jsonb(recipes)->>'cook_time_minutes')::integer AS cook_time_minutes,
        estimated_cook_time_minutes,image_url,
        jsonb_build_object('인분추정',cooking->'인분추정',
            '중량추정',cooking->'중량추정','인분검토필요',cooking->'인분검토필요',
            '영양추정',cooking->'영양추정','조리시간_분',cooking->'조리시간_분',
            '이미지',cooking->'이미지') AS cooking'''
    return fields.replace('{cuisine}', 'cuisine,' if cuisine else '')


def meal_snapshot(item_id,name,quantity,quantity_type,facts,*,recipe_ref=None,basis):
    """Six DB nutrient states plus separately preserved optional dietary fiber."""
    def state(key):
        value=facts.get(key)
        return {'unit':'kcal' if key=='energy_kcal' else 'mg' if key=='sodium_mg' else 'g',
                **({'status':'calculated','amount':value,'basis':basis} if value is not None else
                   {'status':'pending','amount':None,'reason':'verified_nutrition_basis_missing'})}
    item={'id':uid(item_id),'name':name,'quantity':quantity,
          'quantity_type':'whole_recipe_ratio' if quantity_type=='ratio' else quantity_type,
          'nutrition':{key:state(key) for key in WEEK_NUTRIENTS if key!='fiber_g'},
          'additional_nutrition':{'fiber_g':state('fiber_g')}}
    if recipe_ref: item['recipe_ref']=recipe_ref
    return item


def meal_nutrition(items):
    totals = {}
    for nutrient in WEEK_NUTRIENTS:
        values = []
        for item in items:
            fact = obj(item.get('nutrition')).get(nutrient)
            if nutrient == 'fiber_g' and fact is None:
                fact = obj(item.get('nutrition')).get('dietary_fiber_g') or obj(item.get('additional_nutrition')).get('fiber_g')
            # Stored meal amounts are already consumed totals, not per serving.
            value = number(fact.get('amount')) if isinstance(fact,dict) and fact.get('status') == 'calculated' else None
            values.append(value)
        totals[nutrient] = math.fsum(values) if values and all(v is not None for v in values) else None
    return totals


def recipe_cuisine_available(db):
    if not getattr(db, 'is_postgres', False):
        return True
    return bool(db.execute(_CUISINE_SQL).fetchone()['available'])


class Repository:
    def __init__(self, db, account_id):
        self.db, self.account_id = db, entity_id(account_id)
        self._recipe_cuisine_available = None

    def _has_recipe_cuisine(self):
        """Allow the app to start before the owner-run column migration lands."""
        if self._recipe_cuisine_available is None:
            self._recipe_cuisine_available = recipe_cuisine_available(self.db)
        return self._recipe_cuisine_available

    def _member_query(self, ids, *, ids_only=False):
        query = 'SELECT ' + ('id' if ids_only else '*') + ' FROM kini_private.members WHERE account_id=?'
        params = (self.account_id,)
        if ids is not None:
            selected = sorted({entity_id(i) for i in ids})
            query += ' AND id IN (' + ','.join('?' for _ in selected) + ')' if selected else ' AND FALSE'
            params += tuple(selected)
        return query + ' ORDER BY id', params

    @staticmethod
    def _selected_members(rows, ids):
        rows = list(rows)
        if ids is not None and {entity_id(r['id']) for r in rows} != {entity_id(i) for i in ids}:
            raise PermissionError('선택한 구성원의 접근 권한이 없습니다.')
        return rows

    def members(self, ids=None, *, include_feature_consents=False):
        ids = tuple(ids) if ids is not None else None
        rows = self.db.execute(*self._member_query(ids))
        return [profile(row, include_feature_consents=include_feature_consents)
                for row in self._selected_members(rows, ids)]

    def _ranking_queries(self, ids, source):
        if not ids:
            raise ValueError('참여자를 선택해 주세요.')
        return [self._member_query(ids), (inventory_select(self.db, _RANKING_STOCK_SQL), (self.account_id,)),
                ("""SELECT settings->'inventory_storage_classes' AS inventory_storage_classes
                    FROM kini_private.accounts WHERE id=?""", (self.account_id,)),
                (RECIPE_RELEASE_SQL, (source,))]

    def _ranking_scope(self, ids, source, members, inventory, settings, release):
        people = [profile(row) for row in self._selected_members(members, ids)]
        account = settings.fetchone()
        stock = self._inventory_rows(inventory, settings=dict(account) if account else {})
        return people, stock, self._release_row(release.fetchone(), source)

    def recommendation_inputs(self, ids, *, revalidate_only, today):
        """One scoped flight for independent inputs, repeated fresh before publication."""
        from .recommendation_preparation import prepared_history
        source = recipe_source()
        queries = self._ranking_queries(ids, source)
        check_cuisine = self._recipe_cuisine_available is None and getattr(self.db, 'is_postgres', False)
        if check_cuisine:
            queries.append((_CUISINE_SQL, ()))
        prepared = None
        if not revalidate_only:
            prepared = prepared_history(self, ids, today)
            queries.append(prepared.validation_query() if prepared else
                           self._meal_query('0001-01-01', str(today), ids))
        members, inventory, settings, release, *extra = self.db.read_batch(queries)
        people, stock, release = self._ranking_scope(ids, source, members, inventory, settings, release)
        if check_cuisine:
            self._recipe_cuisine_available = bool(extra.pop(0).fetchone()['available'])
        memory = None
        if not revalidate_only:
            if prepared and prepared.matches(extra[0], release):
                memory = prepared.memory
            else:
                meals = None if prepared else self._meal_rows(extra[0], set(ids))
                memory = weekly_memory(self, people, today=today, meals=meals)
        return people, stock, release, memory

    def revalidation_inputs(self, ids, recipe_ids, ingredient_ids):
        """Batch fresh reads for the shortlist. Only lookup IDs come from the first pass."""
        if not recipe_ids:
            raise ValueError('확인할 레시피를 선택해 주세요.')
        ingredient_ids = set(ingredient_ids)
        source = recipe_source()
        queries = self._ranking_queries(ids, source)
        marks = ','.join('?' for _ in recipe_ids)
        queries.append((f"""SELECT recipes.* FROM public.recipes WHERE id IN ({marks})
            AND release_id IN (SELECT release_id FROM sources.active_data_releases
                WHERE source_code=? AND release_status='published') ORDER BY id""", (*recipe_ids, source)))
        if ingredient_ids:
            marks = ','.join('?' for _ in ingredient_ids)
            queries.append((f'SELECT {PREVIEW_FIELDS} FROM public.ingredients WHERE id IN ({marks}) ORDER BY id',
                            tuple(sorted(ingredient_ids))))
        members, inventory, settings, release, rows, *catalog = self.db.read_batch(queries)
        people, stock, active = self._ranking_scope(ids, source, members, inventory, settings, release)
        if not active:
            # Preserve the normal source-specific unavailable response.
            return people, stock, None, {}
        recipes = [recipe(row, active['version'], source) for row in rows
                   if str(row['release_id']) == active['release_id']]
        needed = recipe_ingredient_ids(recipes)
        catalog_rows = catalog[0] if catalog else ()
        ingredients = {row['id']: dict(row) for row in catalog_rows if row['id'] in needed}
        # A line may have been relinked while the external ranker was running.
        missing = needed - ingredient_ids
        if missing:
            ingredients.update(self.ingredients(include_images=False, ids=sorted(missing), preview=True))
        return people, stock, recipes, ingredients

    def member_feature_consent(self, member_id, scope):
        from .feature_consents import state
        row = self.db.execute('SELECT profile FROM kini_private.members WHERE account_id=? AND id=?',
                              (self.account_id, entity_id(member_id))).fetchone()
        if not row:
            raise PermissionError('선택한 구성원의 접근 권한이 없습니다.')
        return state(row['profile'], scope)['granted']

    def meal_feedback(self, record_id, data=None):
        """Read or update one confirmed cooking record in the current transaction."""
        query = """SELECT member_id, feedback FROM kini_private.meals
                   WHERE account_id=? AND id=? AND status='confirmed'"""
        changes = {}
        if data is not None:
            if not isinstance(data, dict) or set(data) - (MEAL_FEEDBACK_CHOICES.keys() | {'respondent_member_id', 'household_id'}):
                raise ValueError('평가 항목을 확인해 주세요.')
            changes = {key: data[key] for key in MEAL_FEEDBACK_CHOICES if key in data}
            if not any(value is not None for value in changes.values()) or any(
                value is not None and value not in MEAL_FEEDBACK_CHOICES[key] for key, value in changes.items()
            ):
                raise ValueError('맛, 간, 난이도 중 하나 이상을 선택해 주세요.')
            query += ' FOR UPDATE'
        key = (self.account_id, entity_id(record_id))
        row = self.db.execute(query, key).fetchone()
        if row is None:
            return None
        feedback = obj(row['feedback'])
        if data is None:
            return feedback
        respondent = data.get('respondent_member_id')
        if respondent and entity_id(respondent) != entity_id(row['member_id']):
            raise PermissionError('평가 대상 구성원을 확인해 주세요.')
        updated = {**feedback, **changes}
        if updated != feedback:
            self.db.execute('''UPDATE kini_private.meals
                SET feedback=?::jsonb, revision=revision+1, updated_at=CURRENT_TIMESTAMP
                WHERE account_id=? AND id=? AND status='confirmed' ''',
                (json.dumps(updated), *key))
        return updated

    @staticmethod
    def _release_row(row, source):
        if not row or row['rights_status'] != 'approved' or row['status'] != 'published':
            return None
        return {'release_id':str(row['release_id']), 'version':row['cache_version'], 'source':source}

    def release(self, source=None):
        source = recipe_source() if source is None else source
        return self._release_row(self.db.execute(RECIPE_RELEASE_SQL, (source,)).fetchone(), source)

    def inventory_recipe_inputs(self):
        """Read independent stock/release facts together in this scoped transaction."""
        if not hasattr(self.db, 'read_batch'):
            return self.inventory(), self.release()
        source = recipe_source()
        stock, release = self.db.read_batch([
            (inventory_select(self.db, INVENTORY_CATALOG_SQL), (self.account_id,)),
            (RECIPE_RELEASE_SQL, (source,)),
        ])
        return self._inventory_rows(stock), self._release_row(release.fetchone(), source)

    def inventory_recipe_candidates(self, stock_ids, release):
        """Keep the original inventory list and look beyond early runs of sweets."""
        from .recipe_meal_roles import CATEGORY_ROLES

        if not release:
            return []
        if release['source'] != '10000recipe':
            return self.recipes(release=release)
        if not stock_ids:
            return []
        meals = [cat for cat, role in CATEGORY_ROLES.items() if role in {'main', 'side', 'soup'}]
        stock_marks = ','.join('?' for _ in stock_ids)
        meal_marks = ','.join('?' for _ in meals)
        # Give each list a bounded set of extra meals. Stock presence is a
        # prefilter only: the API still checks mappings, expiry and amounts.
        sql = f'''WITH candidates AS MATERIALIZED (
            SELECT id, category FROM public.recipes r WHERE release_id=? AND EXISTS (
                SELECT 1 FROM public.recipe_ingredients i
                WHERE i.recipe_id=r.id AND i.ingredient_id IN ({stock_marks})
            ) ORDER BY id LIMIT ?
        ), initial AS (
            SELECT id FROM candidates ORDER BY id LIMIT ?
        ), later_meals AS NOT MATERIALIZED (
            SELECT c.id, EXISTS (
                SELECT 1 FROM public.recipe_ingredients i JOIN public.ingredients p ON p.id=i.ingredient_id
                WHERE i.recipe_id=c.id AND p.storage_type IN ('refrigerated','frozen')
                  AND i.ingredient_id NOT IN ({stock_marks}) LIMIT 1 OFFSET 0
            ) AS missing_cold
            FROM candidates c WHERE c.id > (SELECT max(id) FROM initial) AND c.category IN ({meal_marks})
        ), extra AS (
            SELECT id FROM later_meals WHERE NOT missing_cold ORDER BY id LIMIT ?
        ), extra_review AS (
            SELECT id FROM later_meals WHERE missing_cold ORDER BY id LIMIT ?
        )
        SELECT * FROM public.recipes WHERE id IN (
            SELECT id FROM initial UNION ALL SELECT id FROM extra UNION ALL SELECT id FROM extra_review
        )
        ORDER BY id'''
        args = (release['release_id'], *stock_ids, INVENTORY_SCAN_LIMIT, MANRE_CANDIDATE_LIMIT,
                *stock_ids, *meals, INVENTORY_EXTRA_MEALS, INVENTORY_EXTRA_MEALS)
        return [recipe(row, release['version'], release['source']) for row in self.db.execute(sql, args)]

    def recipes(self, *, ids=None, term='', max_minutes=None, limit=None, offset=0,
                stock_ids=(), require_stock=False, release=None, summary=False, required_names=(), cuisine=None,
                search=False, references_only=False, available_stock_ids=None):
        release = self.release() if release is None else release
        if not release or (ids is not None and not ids) or (require_stock and not stock_ids):
            return []
        conditions = ['release_id=?']
        parameters = [release['release_id']]
        if ids is not None:
            conditions.append('id IN (' + ','.join('?' for _ in ids) + ')')
            parameters.extend(ids)
        if references_only:
            # Compact history references need identity only, not ingredients and instructions.
            rows = self.db.execute('SELECT id FROM public.recipes WHERE ' + ' AND '.join(conditions), parameters)
            return [{'id':r['id'], 'release_id':release['release_id'], 'version':release['version'],
                     'catalog_source':release['source']} for r in rows]
        if term:
            conditions.append("lower(name) LIKE lower(?) ESCAPE '!'")
            parameters.append(recipe_name_pattern(term))
        # Retrieve matching ingredients before the bounded shortlist. Presence
        # and safety are still checked with whole culinary identities afterwards.
        for label in required_names:
            conditions.append("ingredients::text LIKE ? ESCAPE '!'" if getattr(self.db,'is_postgres',False)
                              else "ingredients LIKE ? ESCAPE '!'")
            parameters.append(recipe_name_pattern(label))
        has_cuisine = self._has_recipe_cuisine()
        if cuisine is not None:
            if not getattr(self.db, 'is_postgres', False):
                terms=cuisine_terms(cuisine)
                if cuisine != 'other':
                    conditions.append('('+' OR '.join('name LIKE ?' for _ in terms)+')')
                    parameters.extend('%'+word+'%' for word in terms)
            elif not has_cuisine:
                if cuisine != 'other':
                    terms=cuisine_terms(cuisine)
                    conditions.append('('+' OR '.join('name LIKE ?' for _ in terms)+')')
                    parameters.extend('%'+word+'%' for word in terms)
            elif cuisine == 'other':
                conditions.append('cuisine=?')
                parameters.append(cuisine)
            else:
                # The persisted classification is authoritative. The legacy
                # name fallback keeps pre-column SQLite fixtures compatible.
                terms=cuisine_terms(cuisine)
                conditions.append('(cuisine=? OR (cuisine IS NULL AND ('+' OR '.join('name LIKE ?' for _ in terms)+')))')
                parameters.extend((cuisine, *('%'+word+'%' for word in terms)))
        if max_minutes is not None:
            conditions.append('estimated_cook_time_minutes BETWEEN 1 AND ?')
            parameters.append(max_minutes)
        postgres = getattr(self.db, 'is_postgres', False)
        if postgres and available_stock_ids is not None:
            # The structured recipe lines are the facts used by stock_for.
            # Reject only a known positive cold ingredient with no usable lot.
            # Unresolved storage types, unknown amounts and zero-weight lines
            # still reach normal validation. Ambient ingredients are assumed on hand.
            conditions.append("""NOT EXISTS (
                SELECT 1
                FROM jsonb_array_elements(COALESCE(recipes.ingredients,'[]'::jsonb)) AS item(line)
                JOIN public.ingredients i ON i.id=item.line->>'식자재ID'
                WHERE jsonb_typeof(item.line)='object'
                  AND NOT jsonb_exists(item.line,'항목유형')
                  AND i.storage_type IN ('refrigerated','frozen')
                  AND CASE WHEN jsonb_typeof(item.line->'중량_g')='number'
                           THEN (item.line->>'중량_g')::numeric > 0 ELSE false END
                  AND NOT (i.id=ANY(?::text[]))
            )""")
            parameters.append(list(available_stock_ids))
        fields = recipe_fields(summary, postgres, search, has_cuisine)
        filtered = 'FROM public.recipes WHERE ' + ' AND '.join(conditions)
        if (postgres and search and not stock_ids and ids is None and limit is None and not offset
                and release['source'] == '10000recipe'):
            from .recipe_search_snapshot import search as snapshot_search
            time_only = (max_minutes if not term and not required_names and cuisine is None
                         and available_stock_ids is None else None)
            rows = snapshot_search(self.db, release, fields, filtered, parameters, time_only=time_only)
            if rows is not None:
                return [recipe(row, release['version'], release['source']) for row in rows]
        query = f'SELECT {fields} {filtered}'
        order = 'id'
        if stock_ids:
            marks = ','.join('?' for _ in stock_ids)
            stock_match = ('EXISTS (SELECT 1 FROM public.recipe_ingredients AS item '
                           f'WHERE item.recipe_id=recipes.id AND item.ingredient_id IN ({marks}))')
            if postgres and not require_stock and limit is not None and limit > 0 and not offset:
                # Keep the CASE ordering (matching IDs first) without sorting the entire release.
                # Fill any remaining slots in the same snapshot; skip that scan when full.
                sql = f'''WITH matching AS MATERIALIZED (
                    SELECT id {filtered} AND {stock_match} ORDER BY id LIMIT ?
                ), chosen AS (
                    SELECT id, 0 AS stock_order FROM matching
                    UNION ALL
                    SELECT id, 1 AS stock_order FROM (
                        SELECT id {filtered} AND NOT {stock_match} ORDER BY id
                        LIMIT (SELECT ? - count(*) FROM matching)
                    ) AS remaining
                )
                SELECT {fields} FROM public.recipes JOIN chosen USING (id)
                ORDER BY chosen.stock_order, chosen.id'''
                args = (*parameters, *stock_ids, limit)
                return [recipe(row, release['version'], release['source'])
                        for row in self.db.execute(sql, (*args, *args))]
            if require_stock:
                query += ' AND ' + stock_match
            else:
                order = f'CASE WHEN {stock_match} THEN 0 ELSE 1 END,id'
            parameters.extend(stock_ids)
        sql = query + ' ORDER BY ' + order
        if limit is not None:
            sql += ' LIMIT ? OFFSET ?'
            parameters.extend((limit, offset))
        return [recipe(row, release['version'], release['source']) for row in self.db.execute(sql, parameters)]

    def owned_cooking_recipe(self, session_id):
        """Resolve one existing owned MFDS cooking reference, never a shortlist.

        A published, approved historical MFDS release may have no active pointer.
        Ownership and the stored recipe identity are checked in the same query;
        this path does not enable new recommendations or cooking starts.
        """
        if (not getattr(self.db, 'is_postgres', False)
                or os.getenv('KINI_PRIVATE_STORAGE_VERSION') != 'compact_v2'
                or not canonical_private_storage()):
            return None
        from .private_ids import cooking_id
        row = self.db.execute('''SELECT kini_private.read_owned_cooking_recipe(?,?) AS owned_recipe''',
            (self.account_id, cooking_id(session_id))).fetchone()
        if not row or row['owned_recipe'] is None:
            return None
        value = obj(row['owned_recipe'])
        source = value.pop('owned_source_code')
        content_hash = value.pop('owned_content_sha256')
        version = 'published:' + str(value['release_id']) + ':' + content_hash
        if not 1 <= len(version) <= 160:
            raise ValueError('기존 조리의 레시피 버전을 확인해 주세요.')
        return recipe(value, version, source)

    def recipe_page(self, term, limit, offset, *, summary=False):
        release = self.release()
        if not release:
            return [], 0, None
        if hasattr(self.db, 'read_batch'):
            where = " FROM public.recipes WHERE release_id=? AND lower(name) LIKE lower(?) ESCAPE '!'"
            args = (release['release_id'], recipe_name_pattern(term))
            count, page = self.db.read_batch([
                ('SELECT count(*) AS total' + where, args),
                ('SELECT ' + recipe_fields(summary, getattr(self.db, 'is_postgres', False)) + where + ' ORDER BY id LIMIT ? OFFSET ?',
                 (*args, limit, offset)),
            ])
            return ([recipe(row, release['version'], release['source']) for row in page],
                    count.fetchone()['total'], release)
        total = self.db.execute("SELECT count(*) AS total FROM public.recipes WHERE release_id=? AND lower(name) LIKE lower(?) ESCAPE '!'",
                                (release['release_id'], recipe_name_pattern(term))).fetchone()['total']
        rows = self.recipes(term=term, limit=limit, offset=offset, release=release, summary=summary) if offset < total else []
        return rows, total, release

    def ingredients(self, *, include_images=True, ids=None, ranking=False, preview=False):
        """Read catalog facts and, when requested, the public image URL."""
        if ids is not None and not ids:
            return {}
        fields = PREVIEW_FIELDS if preview else RANKING_FIELDS if ranking else INGREDIENT_FIELDS
        if (ranking and not preview and not include_images and ids and len(ids) >= 50 and getattr(self.db, 'is_postgres', False)):
            from .recipe_search_snapshot import ranking_ingredients
            cached = ranking_ingredients(self.db, fields, ids)
            if cached is not None:
                return cached
        if include_images:
            fields += ',image_url'
        query = f'SELECT {fields} FROM public.ingredients'
        if ids is not None:
            query += ' WHERE id IN (' + ','.join('?' for _ in ids) + ')'
        rows = self.db.execute(query + ' ORDER BY id', tuple(ids or ()))
        return {row['id']: dict(row) for row in rows}

    def cooking_ingredients(self, ids, *, with_conversions):
        """Fetch only this dish's facts, in one trip even for several count units."""
        if not with_conversions or not ids:
            return self.ingredients(include_images=False, ids=ids)
        marks = ','.join('?' for _ in ids)
        rows = self.db.execute(f'''SELECT i.id,i.name,i.category,i.nutrition,i.details,i.storage_type,
                   c.unit_name,c.grams,c.basis_quantity,c.source_payload
            FROM public.ingredients i LEFT JOIN public.ingredient_conversions c ON c.ingredient_id=i.id
            WHERE i.id IN ({marks}) ORDER BY i.id''', tuple(ids))
        result = {}
        for row in rows:
            key = row['id']
            if key not in result:
                result[key] = {field: row[field] for field in INGREDIENT_FIELDS.split(',')}
                result[key]['conversion_rows'] = []
            if row['unit_name'] is not None:
                result[key]['conversion_rows'].append({field: row[field] for field in
                    ('unit_name', 'grams', 'basis_quantity', 'source_payload')})
        return result

    def inventory_ingredient_ids(self):
        rows = self.db.execute('''SELECT DISTINCT ingredient_id FROM kini_private.inventory_items
            WHERE account_id=? AND quantity>0 AND ingredient_id IS NOT NULL ORDER BY ingredient_id''',
            (self.account_id,))
        return [row['ingredient_id'] for row in rows]

    def inventory(self, *, ingredient_catalog=None, include_nutrition_status=False):
        if ingredient_catalog is None:
            query = INVENTORY_DISPLAY_SQL if include_nutrition_status else INVENTORY_CATALOG_SQL
        else:
            query = _STOCK_SQL
        rows = self.db.execute(inventory_select(self.db, query), (self.account_id,))
        return self._inventory_rows(rows, ingredient_catalog=ingredient_catalog,
                                    include_nutrition_status=include_nutrition_status)

    def _inventory_rows(self, rows, *, ingredient_catalog=None, include_nutrition_status=False, settings=None):
        from .unit_conversion import inventory_mass_basis, inventory_mass_rules
        if settings is None:
            if hasattr(self, 'account_settings'):
                settings = self.account_settings
            else:
                account = self.db.execute('SELECT settings FROM kini_private.accounts WHERE id=?', (self.account_id,)).fetchone()
                settings = obj(account['settings']) if account else {}
        overrides = obj(settings.get('inventory_storage_classes'))
        stock = []
        items = [dict(row) for row in rows]
        rules = inventory_mass_rules(self.db, items)
        for item in items:
            item['id'] = inventory_item_id(item['id'])
            if ingredient_catalog is None:
                ingredient = {key.removeprefix('catalog_'): item.pop(key)
                              for key in tuple(item) if key.startswith('catalog_')}
                if ingredient.get('id') is None:
                    ingredient = {}
            else:
                ingredient = ingredient_catalog.get(item.get('ingredient_id'), {})
            for key in ('received_at','opened_at','updated_at'):
                if item.get(key) is not None: item[key]=item[key].isoformat() if hasattr(item[key],'isoformat') else str(item[key])
            factor, source = inventory_mass_basis(item, rules.get(item.get('ingredient_id'), ()))
            item['quantity'] = number(item['quantity'])
            item['quantity_g'] = None
            if factor and item['quantity'] is not None:
                grams = factor * Decimal(str(item['quantity']))
                # Suppress residuals from recurring package fractions, without
                # converting a positive balance to a zero-quantity lot.
                item['quantity_g'] = float(round(grams, 6) or grams) if source != 'si' else float(grams)
                if source != 'si':
                    item.update(grams_per_unit=float(factor), mass_basis_source=source)
            # Refrigerated/ambient describe a location, NOT shelf life.
            item['storage_class'] = (ingredient['storage_class'] if 'storage_class' in ingredient else
                                     obj(ingredient.get('details')).get('storage_class'))
            item['storage_class_override'] = overrides.get(item['id'])
            item['storage_type'] = ingredient.get('storage_type','unknown')
            item['canonical_name'] = ingredient.get('name') or item['name']
            item['category']=ingredient.get('category')
            item['image_url'] = ingredient.get('image_url')
            if include_nutrition_status:
                facts, _, _ = nutrients(ingredient.get('nutrition'))
                item['has_nutrition'] = any(value is not None for value in facts.values())
            stock.append(item)
        return stock

    def _meal_query(self, start, end, wanted):
        clause = ' AND member_id IN (' + ','.join('?' for _ in wanted) + ')' if wanted else ''
        return ('''SELECT * FROM kini_private.meals WHERE account_id=?
            AND meal_date>=? AND meal_date<=?''' + clause + ' ORDER BY meal_date,id',
            (self.account_id,start,end, *(sorted(wanted) if wanted else ())))

    def meals(self, start, end, member_ids=None):
        wanted = {entity_id(i) for i in member_ids} if member_ids is not None else None
        if wanted == set(): return []
        rows = self.db.execute(*self._meal_query(start, end, wanted))
        return self._meal_rows(rows, wanted)

    def report_inputs(self, start, end, member_id=None):
        """Fetch independent report inputs together, within this request only."""
        wanted = entity_id(member_id) if member_id else None
        if not hasattr(self.db, 'read_batch'):
            people = self.members([wanted] if wanted else None)
            return people, self.meals(start, end, [p['id'] for p in people]), None
        member_sql = 'SELECT * FROM kini_private.members WHERE account_id=?'
        meal_sql = 'SELECT * FROM kini_private.meals WHERE account_id=? AND meal_date>=? AND meal_date<=?'
        member_args = (self.account_id,)
        meal_args = (self.account_id, start, end)
        if wanted:
            member_sql += ' AND id=?'
            meal_sql += ' AND member_id=?'
            member_args += (wanted,)
            meal_args += (wanted,)
        members, meals, external = self.db.read_batch([
            (member_sql + ' ORDER BY id', member_args),
            (meal_sql + ' ORDER BY meal_date,id', meal_args),
            ("SELECT to_regclass('kini_private.external_meals') IS NOT NULL "
             "AND to_regclass('kini_private.external_meal_members') IS NOT NULL AS available", ()),
        ])
        people = [profile(row) for row in members]
        if wanted and not people:
            raise PermissionError('선택한 구성원의 접근 권한이 없습니다.')
        return people, self._meal_rows(meals, {p['id'] for p in people}), external.fetchone()['available']

    @staticmethod
    def _meal_rows(rows, wanted):
        result = []
        for raw in rows:
            row = dict(raw); row['id'],row['member_id'] = entity_id(row['id']),entity_id(row['member_id'])
            if wanted is not None and row['member_id'] not in wanted: continue
            row['items'],row['feedback'] = obj(row['items'],list),obj(row['feedback'])
            row['meal_date'] = str(row['meal_date'])
            result.append(row)
        return result

    def recommendation_identity(self, request_id):
        """Authorize voice auxiliaries without loading culinary decision data.

        Missing and foreign IDs deliberately share the existing access-denied
        result. Actual recommendation/refinement/cooking still hydrate normally.
        """
        row = self.db.execute('SELECT id FROM kini_private.recommendations WHERE account_id=? AND id=?',
            (self.account_id, recommendation_id(request_id))).fetchone()
        if not row:
            raise PermissionError('추천에 접근할 수 없습니다.')
        return {'id': recommendation_id(row['id'])}

    def _stored_recommendation(self, request_id):
        row = self.db.execute('SELECT * FROM kini_private.recommendations WHERE account_id=? AND id=?',
            (self.account_id,recommendation_id(request_id))).fetchone()
        if not row: raise PermissionError('추천에 접근할 수 없습니다.')
        result = dict(row)
        if result.get('request_key') is not None: result['request_key']=runtime_key(result['request_key'])
        for key,kind in (('conditions',dict),('candidates',list),('participant_ids',list)):
            result[key] = obj(result[key],kind)
        result['id'] = recommendation_id(result['id'])
        return result

    def recommendation(self, request_id):
        return self._restore_recommendation(self._stored_recommendation(request_id))

    def recommendation_conditions(self, request_id):
        """Read saved conditions without hydrating recipes, inventory or outcomes."""
        return self.cooking_scope(request_id)['conditions']

    def cooking_scope(self, request_id):
        """Read current ownership, eaters and rules without rebuilding every suggested dish."""
        from .recommendation_storage import conditions_for_runtime
        row = self.db.execute('SELECT participant_ids,conditions FROM kini_private.recommendations '
                              'WHERE account_id=? AND id=?',
                              (self.account_id, recommendation_id(request_id))).fetchone()
        if not row:
            raise PermissionError('추천에 접근할 수 없습니다.')
        ids, conditions = obj(row['participant_ids'], list), obj(row['conditions'])
        if 'menu' in conditions:
            conditions = conditions_for_runtime(conditions, self.account_id, ids)
        return {'participant_ids': ids, 'conditions': conditions}

    def _cooking_inputs(self, ids, recipe_id, *, source_only=False, overrides=()):
        """Read the current recipe, scope and public catalog version in one flight."""
        from .recipe_search_snapshot import (COOKING_CATALOG_VERSION, cooking_catalog,
                                             cooking_catalog_available)
        source = recipe_source()
        verify = cooking_catalog_available()
        statements = [
            self._member_query(ids),
            (inventory_select(self.db, _STOCK_SQL),
             (self.account_id,)),
            ('SELECT settings FROM kini_private.accounts WHERE id=?', (self.account_id,)),
            (RECIPE_RELEASE_SQL, (source,)),
            (COOKING_CATALOG_VERSION, ()),
            ('''SELECT recipes.* FROM public.recipes WHERE id=? AND release_id IN
                (SELECT release_id FROM sources.active_data_releases
                 WHERE source_code=? AND release_status='published')''', (recipe_id, source)),
        ]
        names_sql = 'SELECT id,name FROM public.ingredients ORDER BY id'
        if not verify:
            statements.append((names_sql if source_only else
                               f'SELECT {INGREDIENT_FIELDS} FROM public.ingredients ORDER BY id', ()))
        members, inventory, settings, release, version, recipes, *extra = self.db.read_batch(statements)
        people = [profile(row) for row in self._selected_members(members, ids)]
        active = self._release_row(release.fetchone(), source)
        row = recipes.fetchone()
        if not active or not row or str(row['release_id']) != active['release_id']:
            raise ValueError('레시피가 변경됐습니다. 다시 추천해 주세요.')
        dish = recipe(row, active['version'], source)
        digest = version.fetchone()['digest']
        ingredients = cooking_catalog(INGREDIENT_FIELDS, digest) if verify else None
        inventory = list(inventory)
        if source_only and ingredients is None:
            # Keep every possible exact-name match (including ambiguous names)
            # without transferring nutrition and provenance for unrelated foods.
            from .pre_cooking_preparation import label_key
            names = {label_key(line['name']) for line in dish['ingredients']}
            needed = recipe_ingredient_ids([dish])
            needed.update(line['ingredient_id'] for line in overrides if line.get('ingredient_id'))
            needed.update(item['ingredient_id'] for item in inventory if item['ingredient_id'])
            index = extra[0] if extra else self.db.execute(names_sql)
            needed.update(item['id'] for item in index if label_key(item['name']) in names)
            ingredients = self.ingredients(include_images=False, ids=sorted(needed))
        elif ingredients is None:
            ingredients = ({item['id']:dict(item) for item in extra[0]} if extra else
                           self.ingredients(include_images=False))
        account = settings.fetchone()
        stock = self._inventory_rows(inventory, ingredient_catalog=ingredients,
                                     settings=obj(account['settings']) if account else {})
        return dish, ingredients, stock, people, digest

    def preparation_inputs(self, request_id, recipe_id, *, stored=None, with_people=False, source_only=False):
        """Load the selected candidate and its current evidence once per request."""
        result = stored if stored is not None else self._stored_recommendation(request_id)
        if result['id'] != recommendation_id(request_id) or str(result['account_id']) != str(self.account_id):
            raise PermissionError('추천에 접근할 수 없습니다.')
        if result['status'] not in {'completed', 'no_safe_recommendation'}:
            raise ValueError('추천을 다시 확인해 주세요.')
        selected = [item for item in result['candidates'] if item.get('recipe_id') == recipe_id]
        if not selected:
            raise ValueError('레시피가 변경됐습니다. 다시 추천해 주세요.')
        result['candidates'] = selected
        batched = with_people and getattr(self.db, 'is_postgres', False) and hasattr(self.db, 'read_batch')
        if batched:
            recipe, ingredients, stock, people, digest = self._cooking_inputs(
                result['participant_ids'], recipe_id, source_only=source_only,
                overrides=(line for candidate in selected
                           for line in (candidate.get('overrides') or {}).get('ingredients', [])))
            result['_preparation_catalog_digest'] = digest
        else:
            recipe = next(iter(self.recipes(ids=[recipe_id])), None)
            if not recipe:
                raise ValueError('레시피가 변경됐습니다. 다시 추천해 주세요.')
            ingredients = self.ingredients(include_images=False)
            stock = self.inventory(ingredient_catalog=ingredients)
            if with_people:
                people = self.members(result['participant_ids'])
        inputs = ([recipe], ingredients, stock)
        facts = self._restore_recommendation(result, inputs=inputs), recipe, ingredients, stock
        return (*facts, people) if with_people else facts

    def _restore_recommendation(self, result, *, inputs=None):
        from .recommendation_storage import conditions_for_runtime, hydrate_candidates, read_outcome
        if 'menu' in result['conditions']:
            result['warnings'] = obj(result.get('warnings'),list)
            result['conditions'] = conditions_for_runtime(result['conditions'], self.account_id, result['participant_ids'])
            result['candidates'] = hydrate_candidates(self, result['candidates'], result['warnings'], result['conditions'], inputs=inputs)
            # Preparation uses the stored review and current evidence, not
            # recommendation-display metadata from the operation log.
            if inputs is None:
                result['conditions']['_outcome'] = read_outcome(self, result)
            return result
        minimal=[c for c in result['candidates'] if set(obj(c.get('recipe_ref')))=={'id'}]
        if minimal:
            from .lg_kini_recommendations import reference
            rows = inputs[0] if inputs is not None else self.recipes(ids=sorted({c['recipe_ref']['id'] for c in minimal}))
            current={r['id']:r for r in rows}
            for candidate in minimal:
                row=current.get(candidate['recipe_ref']['id'])
                if not row:continue
                ref=reference(row)
                candidate.update(recipe_ref=ref,source=ref,catalog_release_id=row['release_id'])
                for key,value in (('ingredients',row['ingredients']),('steps',row['steps']),('nutrition_per_serving',row['nutrition'])):
                    if key not in candidate: candidate[key]=value
        return result

    def _candidate_ids(self, items):
        if not canonical_private_storage():
            return [item.get('id') or str(uuid4()) for item in items]
        if not getattr(self.db, 'is_postgres', False) or len(items) < 2:
            return [new_resource_id(self.db, 'CA') for _ in items]
        # One round trip. The existing DB allocator still issues each ID,
        # including when other households allocate candidates concurrently.
        return [row['id'] for row in self.db.execute(
            "SELECT kini_private.next_resource_id('CA') AS id FROM generate_series(1, ?) AS g(n) ORDER BY n",
            (len(items),))]

    def condition_ingredient_names(self, *conditions):
        """Only ingredient rules need the name index, including ambiguous aliases."""
        keys = ('required_ingredients', 'featured_ingredients', 'excluded_ingredients', 'ingredient_preferences')
        if not any(c.get(k) for c in conditions if 'menu' not in c for k in keys):
            return None
        return {row['id']: row for row in self.db.execute('SELECT id,name FROM public.ingredients ORDER BY id')}

    def save_recommendation(self, conditions, result, *, request_key=None):
        """An explicit scoped write; compact_v2 never puts execution logs in conditions."""
        from .recommendation_storage import enabled, conditions_for_storage, candidates_for_storage, OUTCOME_KEYS
        compact = enabled()
        identifier = None if compact else str(uuid4())
        recommended=result.get('recommendations',[])
        items = [*recommended, *result.get('allergy_review_candidates', [])]
        candidates = [{**c, 'id': cid, 'rank': rank}
            for rank, (c, cid) in enumerate(zip(items, self._candidate_ids(items), strict=True), 1)]
        runtime_conditions = conditions
        warnings=list(result.get('warnings', []))
        if compact:
            candidates_stored,warnings = candidates_for_storage(candidates,warnings)
            conditions = conditions_for_storage(conditions, self.condition_ingredient_names(conditions))
            status = {'recommendations_available':'completed', 'no_safe_recommendation':'no_safe_recommendation',
                      'api_error':'api_error'}.get(result.get('status'),'failed')
            if result.get('ai_error_code')=='provider_timeout': status='provider_timeout'
        else:
            candidates_stored = candidates
            conditions = {**conditions, '_outcome':{k:result[k] for k in OUTCOME_KEYS if k in result}}
            status = 'completed' if result.get('status') in {'recommendations_available','no_safe_recommendation'} and candidates else 'failed'
        with self.db:
            from .private_deletion import assert_not_deleted
            locked = self.db.execute('SELECT id,settings FROM kini_private.accounts WHERE id=? FOR UPDATE',
                                     (self.account_id,)).fetchone()
            if not locked:
                raise PermissionError()
            assert_not_deleted(self, account_settings=obj(locked['settings']))
            ids = runtime_conditions['participant_ids']
            self._selected_members(self.db.execute(*self._member_query(ids, ids_only=True)), ids)
            if compact: identifier = new_private_id(self.db,'RC')
            columns = ',warnings' if compact else ''
            marks = ',?::jsonb' if compact else ''
            values = (identifier,self.account_id,server_nonce(uuid_id(request_key) if request_key else str(uuid4())),
                      json.dumps(runtime_conditions['participant_ids']),json.dumps(conditions,ensure_ascii=False),
                      json.dumps(candidates_stored,ensure_ascii=False),status)
            self.db.execute('INSERT INTO kini_private.recommendations '
                '(id,account_id,request_key,participant_ids,conditions,candidates,status,completed_at'+columns+') '
                'VALUES (?,?,?,?::jsonb,?::jsonb,?::jsonb,?,CURRENT_TIMESTAMP'+marks+')',
                (*values,*((json.dumps(warnings,ensure_ascii=False),) if compact else ())))
            if compact:
                details = {'recommendation_id':identifier,**{k:result[k] for k in OUTCOME_KEYS if k in result and k!='warnings'}}
                self.db.execute("""INSERT INTO kini_private.operation_logs
                    (id,account_id,category,event_name,dedupe_key,status,details)
                    VALUES (?,?,'ai','recommendation_execution',?,?,?::jsonb)""",
                    (new_resource_id(self.db,'OL'),self.account_id,'recommendation_execution:'+identifier,
                     'success' if status in {'completed','no_safe_recommendation'} else 'failed',json.dumps(details,ensure_ascii=False)))
        return {**result,'request_id':identifier,'recommendations':candidates[:len(recommended)],
                'allergy_review_candidates':candidates[len(recommended):]}



def weekly_memory(repo, people, *, today=None, meals=None):
    """Rebuild from current confirmed per-profile meals; do not update profiles."""
    from .recipe_combinations import canonical
    from .weekly_preferences import week_bounds, score_preferences, POLICY_VERSION
    today = today or kst_today()
    monday = today-timedelta(days=today.weekday())
    start,end = monday-timedelta(days=7),monday-timedelta(days=1)
    result = {'window_start':str(start),'window_end':str(end),
        'basis':'previous_completed_kst_calendar_week','directions':[], 'participants':[],
        'recipe_counts':{},'recent_recipe_counts':{},'ingredient_counts':{},'learned':[]}
    previous,last,monday = week_bounds(today)
    if meals is None:
        meals = repo.meals('0001-01-01',str(today),[p['id'] for p in people])
    compact_recipe_ids={item['recipe_id'] for meal in meals for item in meal['items']
                        if isinstance(item,dict) and isinstance(item.get('recipe_id'),str)
                        and not obj(item.get('recipe_ref')).get('id')}
    current_refs={}
    if compact_recipe_ids:
        from .lg_kini_recommendations import reference
        options = {'references_only': True} if isinstance(repo, Repository) else {}
        current_refs={r['id']:reference(r) for r in repo.recipes(ids=sorted(compact_recipe_ids), **options)}
    preference_state = {'explicit':[], 'ratings':{}, 'meals':defaultdict(lambda:defaultdict(set))}
    current_ratings = {}
    names_by_recipe = defaultdict(set)
    recipes, recent, ingredients = Counter(),Counter(),Counter()
    seen_week,seen_recent=set(),set()
    days = defaultdict(lambda:defaultdict(list))
    for meal in meals:
        if meal['status'] != 'confirmed': continue
        day = date.fromisoformat(meal['meal_date']); items = meal['items']
        if not items: continue
        if start <= day <= end and meal['meal_slot'] in REGULAR_MEALS: days[meal['member_id']][day].append(meal)
        for item in items:
            if not isinstance(item,dict) or not valid_number(item.get('quantity')) or item['quantity'] <= 0: continue
            ref = obj(item.get('recipe_ref')) or current_refs.get(item.get('recipe_id'),{})
            rid = ref.get('id')
            if not isinstance(rid,str): continue
            # Recipe identity is release-bound, not name based.
            key = recipe_key(ref)
            meal_key=(day,meal['meal_slot'],key)
            names_by_recipe[key].update(i['name'] for i in obj(item.get('ingredients'),list) if isinstance(i,dict) and isinstance(i.get('name'),str))
            if previous <= day < monday:
                preference_state['meals'][(meal['member_id'],key)][0 if day < last else 1].add(meal['id'])
            if start <= day <= end and meal_key not in seen_week:
                seen_week.add(meal_key)
                recipes[key] += 1
                ingredients.update({canonical(i['name']) for i in obj(item.get('ingredients'),list)
                    if isinstance(i,dict) and isinstance(i.get('name'),str)})
            if today-timedelta(days=6) <= day <= today and meal_key not in seen_recent:
                seen_recent.add(meal_key); recent[key] += 1
            feedback = obj(item.get('feedback'))
            # A profile's meal taste belongs to that profile; never distribute
            # one shared assessment across every family member.
            direction = feedback.get('taste')
            if 'taste' in meal['feedback']:
                direction=meal['feedback']['taste'] if len(items)==1 else None
            order=(day,meal['meal_slot'],str(meal['id']))
            personal_key=(meal['member_id'],key)
            if personal_key not in current_ratings or order > current_ratings[personal_key][0]:
                current_ratings[personal_key]=(order,{'good':1,'bad':-1}.get(direction,0))
    signals = defaultdict(set)
    for person in people:
        counts,directions = {},{}
        by_day = days[person['id']]
        for nutrient,target in person.get('targets',{}).items():
            totals=[]
            if not valid_number(target) or target<=0: continue
            for daily in by_day.values():
                if {m['meal_slot'] for m in daily} != REGULAR_MEALS: continue
                values=[meal_nutrition(m['items']).get(nutrient) for m in daily]
                if all(valid_number(v) for v in values): totals.append(math.fsum(values))
            counts[nutrient] = len(totals)
            if len(totals)<3: continue
            mean=math.fsum(totals)/len(totals)
            direction=('increase' if nutrient in {'protein_g','fiber_g'} and mean<target else
                'decrease' if nutrient in {'sodium_mg','sugar_g'} and mean>target else None)
            if direction: directions[nutrient]=direction; signals[nutrient].add(direction)
        result['participants'].append({'member_id':person['id'],'recorded_days':len(by_day),
            'complete_days_by_nutrient':counts,'directions':directions})
    # The current rating is direct evidence; do not wait for five events or
    # count a positive rating again as a recurring-consumption sample.
    from .preference_analysis import cached_current_ratings
    current_ratings = cached_current_ratings(repo, people, meals, current_refs,
        current_ratings, preference_state['meals'], today=today)
    ratings = defaultdict(set)
    for (mid,key),(order,value) in current_ratings.items():
        ratings[key].add(value)
    preference_state['ratings'] = {key:next(iter(values)) if len(values)==1 else 0 for key,values in ratings.items()}
    scores = {}
    for key,names in names_by_recipe.items():
        points,applied,ignored,recurring = score_preferences(preference_state,people,key,names)
        scores[key] = {'points':points,'recurring_weekly':recurring}
        if points:
            result['learned'].extend({'member_id':mid,'feature_type':'recipe','feature_value':key,
                'inference':'prefer' if value>0 else 'avoid','status':'active'}
                for (mid,rid),(order,value) in current_ratings.items() if rid==key and value)
    result['preference_scores'] = scores
    result['preference_policy'] = POLICY_VERSION
    result.update(recipe_counts=dict(recipes),recent_recipe_counts=dict(recent),ingredient_counts=dict(ingredients),
        directions=[{'nutrient':n,'direction':next(iter(ds))} for n,ds in sorted(signals.items()) if len(ds)==1])
    return result


def recipe_key(ref):
    return json.dumps([ref.get('source'),str(ref.get('release_id') or ''),ref.get('id'),str(ref.get('version') or '')],separators=(',',':'))
