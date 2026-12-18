"""Read-only public catalog adapter for sources.* and JSON nutrition."""
from .lg_kini_repository import MANRE_CANDIDATE_LIMIT, PUBLIC_RECIPE_SOURCES, Repository, recipe, nutrients, obj, number, recipe_source, recipe_ingredient_ids
from .public_catalog import ReadResult, PublicRecordMissing, _recipe_image_url
from .recipe_ingredient_display import recipe_ingredient_display


def display_recipes(db, recipes):
    """Fetch only the public facts needed by the current page or detail."""
    from .lg_kini_cooking import ingredient_based_recipes
    ids = sorted(recipe_ingredient_ids(r for r in recipes if r.get('nutrition_status') == 'estimated'))
    catalog = {}
    if ids:
        marks = ','.join('?' for _ in ids)
        rows = db.execute(f'SELECT id,nutrition FROM public.ingredients WHERE id IN ({marks})', ids)
        catalog = {row['id']: row for row in rows}
    return ingredient_based_recipes(recipes, catalog)


class LGPublicCatalog:
    def pointer(self,db,source):
        # The inspected project's nutrition release code is mfds_food_csv.
        source='mfds_food_csv' if source=='mfds_nutrition' else source
        return Repository(db,'00000000-0000-0000-0000-000000000000').release(source)

    def context(self,db,source='mfds_nutrition'):
        p=self.pointer(db,source)
        return [p['release_id'],p['version'],'approved','published'] if p else None

    def read(self,db,source,kind,external_id):
        p=self.pointer(db,source)
        if not p: raise PublicRecordMissing()
        table='recipes' if kind=='recipe' else 'foods' if kind=='food' else None
        if not table: raise PublicRecordMissing()
        key='id' if kind=='recipe' else 'external_id'
        row=db.execute(f'SELECT * FROM public.{table} WHERE release_id=? AND {key}=?',(p['release_id'],external_id)).fetchone()
        if not row: raise PublicRecordMissing()
        raw=dict(row)
        item={'source':source,'kind':kind,'release_id':p['release_id'],'cache_version':p['version'],
            'external_id':external_id,'name':raw['name']}
        if kind=='recipe':
            from .lg_kini_cooking import missing_cooking_weights
            r, = display_recipes(db, [recipe(raw,p['version'],p['source'])])
            basis=r['nutrition_basis']
            item.update(servings=r['servings'],cook_time_minutes=r['cook_time_minutes'],
                cook_time_status=r['cook_time_status'],ingredients_text=r['ingredients_text'],steps=r['steps'],
                missing_cooking_weights=missing_cooking_weights(r['ingredients']),
                nutrition={k:{'amount':v,'basis_amount':basis['amount'],'basis_unit':basis['unit']}
                    for k,v in r['nutrition'].items()},image_url=_recipe_image_url(r['image_url'], source=p['source']))
            if r.get('nutrition_status'):
                item['nutrition_status']=r['nutrition_status']
            display = recipe_ingredient_display(obj(raw.get('cooking')))
            if display:
                item['ingredients_display_text'] = display
            for key in ('servings_status','estimated_weight_per_serving_g','weight_estimate_status','weight_estimate_confidence','weight_estimate_basis'):
                item[key]=r[key]
        else:
            facts,basis,unit=nutrients(raw.get('nutrition'),basis_amount=number(raw['basis_amount']),basis_unit=raw['basis_unit'])
            if basis!=number(raw['basis_amount']) or unit!=raw['basis_unit']:
                facts=dict.fromkeys(facts)
            values={k:number(raw.get(k)) if number(raw.get(k)) is not None else facts.get(k) for k in facts}
            item.update(basis_amount=number(raw['basis_amount']),basis_unit=raw['basis_unit'],nutrients=values)
        return ReadResult(item,'uncached','lg_kini_v2')

    def combination_recipe_rows(self,db):
        p=self.pointer(db,recipe_source())
        if not p: return None,[]
        query='SELECT id AS external_id,name,ingredients_text,cooking FROM public.recipes WHERE release_id=? ORDER BY id'
        args=(p['release_id'],)
        if p['source']=='10000recipe':
            query+=' LIMIT ?'
            args+=(MANRE_CANDIDATE_LIMIT,)
        rows=db.execute(query,args)
        return p['release_id'],[{'external_id':r['external_id'],'name':r['name'],
            'ingredients_text':r['ingredients_text'] or obj(r['cooking']).get('재료원문','')} for r in rows]

    def food_matches(self,db,term):
        if not isinstance(term,str) or not 0<len(term)<=80: raise ValueError()
        p=self.pointer(db,'mfds_nutrition')
        if not p: return []
        rows=db.execute('''SELECT external_id,name,basis_amount,basis_unit FROM public.foods
            WHERE release_id=? AND POSITION(lower(?) IN lower(name))>0
            ORDER BY CASE WHEN name=? THEN 0 ELSE 1 END,name,external_id LIMIT 5''',(p['release_id'],term,term))
        return [{'food_id':r['external_id'],'release_id':p['release_id'],'name':r['name'],
            'basis_amount':number(r['basis_amount']),'basis_unit':r['basis_unit'],'identity_confirmed':False} for r in rows]


def family_context(db,recipe_id, *, draft=None):
    from .family_meals import NUTRIENTS,food_category
    from .lg_kini_cooking import cooking_ingredient_lines, ingredient_based_recipes
    source=obj(draft.get('recipe_ref')).get('source') if draft else None
    catalog=LGPublicCatalog(); p=catalog.pointer(db,source if source in PUBLIC_RECIPE_SOURCES else recipe_source())
    if not p: raise ValueError('공개 레시피 출처 확인 필요')
    raw=db.execute('SELECT * FROM public.recipes WHERE id=? AND release_id=?',(recipe_id,p['release_id'])).fetchone()
    if not raw: raise ValueError('선택한 레시피가 현재 공개 릴리스에 없습니다.')
    r=recipe(raw,p['version'],p['source'])
    lines=cooking_ingredient_lines(draft) if draft else r['ingredients']
    ingredient_ids = recipe_ingredient_ids([r]).union(line['ingredient_id'] for line in lines if line.get('ingredient_id'))
    ingredient_rows = {}
    if ingredient_ids:
        marks = ','.join('?' for _ in ingredient_ids)
        rows = db.execute(f'SELECT id,name,nutrition FROM public.ingredients WHERE id IN ({marks})', sorted(ingredient_ids))
        ingredient_rows = {row['id']:dict(row) for row in rows}
    r, = ingredient_based_recipes([r], ingredient_rows)
    basis=r['nutrition_basis']; values=dict.fromkeys(NUTRIENTS)
    if basis['unit']=='serving' and basis['amount']:
        values={k:(r['nutrition'][k]/basis['amount'] if r['nutrition'][k] is not None else None) for k in NUTRIENTS}
    entries=[]; gaps=[]; tags=['allergen_label_confirmation_required']
    servings=draft.get('planned_servings') if draft else r['servings']
    for index,line in enumerate(lines,1):
        iid=line.get('ingredient_id'); row=ingredient_rows.get(iid)
        if not row: gaps.append('ingredient_mapping_unreviewed'); continue
        facts,amount,unit=nutrients(row['nutrition'])
        grams=line.get('quantity_g'); per=grams/servings if grams is not None and servings else None
        supported=per is not None and amount is not None and amount>0 and unit=='g' and all(facts[k] is not None for k in NUTRIENTS[:5])
        entries.append({'ingredient_code':f'ingredient_{index}','ingredient_id':iid,'display_name':row['name'],
            'public_title':row['name'],'category':food_category(row['name']),
            'grams_per_serving':per,'nutrients':{k:facts[k] for k in NUTRIENTS},'basis_g':amount if unit=='g' else None,
            'numeric_change_supported':supported})
        if not supported: gaps.append('ingredient_grams_or_nutrition_missing')
    if not servings: gaps.append('recipe_total_servings_missing'); tags.append('recipe_total_servings_pending')
    if draft:
        for n in NUTRIENTS:
            values[n]=sum(e['nutrients'][n]*e['grams_per_serving']/e['basis_g'] for e in entries) if (
                len(entries)==len(lines) and entries and all(e['numeric_change_supported'] and e['nutrients'][n] is not None for e in entries)) else None
    from .lg_kini_recommendations import fiber_from_ingredients
    fiber=(r['nutrition']['fiber_g']/basis['amount'] if r['nutrition']['fiber_g'] is not None and basis['unit']=='serving' and basis['amount'] else fiber_from_ingredients(r,ingredient_rows))
    if draft:
        fiber=sum(nutrients(ingredient_rows[e['ingredient_id']]['nutrition'])[0]['fiber_g']*e['grams_per_serving']/e['basis_g'] for e in entries) if entries and len(entries)==len(lines) and all(e['numeric_change_supported'] and nutrients(ingredient_rows[e['ingredient_id']]['nutrition'])[0]['fiber_g'] is not None for e in entries) else None
    public_parts=', '.join(e['public_title'] for e in entries) if draft else r['ingredients_text']
    return {'fiber_per_serving':fiber,'wire':{'recipe_title':r['name'][:120],'ingredients_text':public_parts[:1800],
        'steps':r['steps'][:4],'nutrition_per_serving':values,
        'ingredients':[{k:e[k] for k in ('ingredient_code','public_title','category','grams_per_serving','numeric_change_supported')} for e in entries]},
        'ingredients':entries,'public_ingredient_terms':[e['public_title'] for e in entries],
        'calculation_gaps':sorted(set(gaps)),'tags':tags,'display_recipe_title':r['name'],
        'provenance':{'source':p['source'],'release_id':r['release_id'],'recipe_external_id':r['id'],'version':r['version']}}
