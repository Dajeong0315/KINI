"""Candidate retrieval for the revised DB, followed by the existing privacy chain."""
from .recipe_cuisine import matches_cuisine
from .recommendation_conditions import ingredient_preference_score
from collections import defaultdict
from datetime import date
import math
import os
import unicodedata

from .lg_kini_repository import MANRE_CANDIDATE_LIMIT, PUBLIC_RECIPE_SOURCES, weekly_memory, recipe_key, number, obj, nutrients, recipe_source, recipe_ingredient_ids
from .meal_reporting import kst_today
from .public_catalog import _recipe_image_url
from .recommendation_context import missing_required, storage_priority, candidate_memory, focus_score, featured_ingredient_evidence
from .recipe_combinations import canonical
from .inventory_recipes import COLD_STORAGE_TYPES, UNCONFIRMED_LINKS
from .recipe_meal_roles import menu_role, meal_priority
from .recipe_taste_fit import recipe_taste_score, menu_preference_score


ALLERGY_STATUS_UNKNOWN_REASON = "함께 먹을 가족의 알레르기 정보를 먼저 확인해 주세요."


def reference(recipe):
    public=recipe.get('_reviewed_public_reference')
    if public is not None:
        # Only server-created catalog objects can carry this field; HTTP input
        # schemas and the DB recipe reader never accept client-supplied refs.
        from .substitution_search import approved_recipe_url
        if (not isinstance(public,dict) or set(public)!={'source','id','release_id','version'}
            or public['source'] not in {'reviewed_public_recipe','recipe_adaptation_draft'}
            or public['id']!=recipe['id'] or public['release_id'] is not None
            or not isinstance(public['version'],str) or not 1<=len(public['version'])<=160
            or not approved_recipe_url(recipe.get('_reviewed_source_url'))):
            raise ValueError('공개 레시피 출처 참조를 확인해 주세요.')
        return dict(public)
    return {'source':recipe.get('catalog_source','mfds_recipe'),'id':recipe['id'],
            'release_id':recipe['release_id'], 'version':str(recipe['version'])}


def verified_grams(item):
    """Keep readiness checks limited to measured or confirmed inventory."""
    if item.get('mass_basis_source') == 'confirmed_package':
        return number(item['quantity_g'])
    info=obj(item.get('weight_info'))
    if info.get('status')=='estimated': return None
    if item['unit'] in {'g','kg'}:
        value=number(item['quantity'])
        return value*(1000 if item['unit']=='kg' else 1) if value is not None else None
    return number(info.get('grams')) if info.get('status') in {'exact','known','measured','confirmed'} else None


def recommendation_grams(item):
    """Use the repository's per-unit conversion for menus without certifying it."""
    grams = verified_grams(item)
    if grams is not None:
        return grams
    if item.get('mass_basis_source') in {'ingredient_reference', 'tofu_pack_default'}:
        return number(item.get('quantity_g')) or None
    return None


def references_current(repo,candidates):
    """Recheck release refs or an exact server-owned reviewed public manifest."""
    release=repo.release();reviewed=None
    if not candidates:return bool(release)
    for candidate in candidates:
        ref=candidate.get('recipe_ref',{})
        if ref.get('source') in PUBLIC_RECIPE_SOURCES:
            if not release or (ref.get('source'),ref.get('release_id'),ref.get('version')) != (
                release['source'],release['release_id'],str(release['version'])):return False
        elif ref.get('source')=='reviewed_public_recipe':
            if reviewed is None:reviewed={r['id']:r for r in repo.recipes() if r.get('_reviewed_public_reference')}
            current=reviewed.get(ref.get('id'))
            if not current or current.get('_adaptation_draft') or reference(current)!=ref:return False
        else:return False
    return True


def restore_manre_photos(repo, candidates):
    """Fill photos omitted from stored results whose release is still current."""
    missing = [candidate for candidate in candidates
               if candidate.get('recipe_ref', {}).get('source') == '10000recipe' and not candidate.get('image_url')]
    if not missing:
        return

    release_id = missing[0]['recipe_ref']['release_id']
    ids = [candidate['recipe_ref']['id'] for candidate in missing]
    marks = ','.join('?' for _ in ids)
    rows = repo.db.execute(
        f"""SELECT id, COALESCE(NULLIF(image_url,''), cooking->>'이미지') AS image_url
              FROM public.recipes WHERE release_id=? AND id IN ({marks})""",
        (release_id, *ids),
    )
    images = {row['id']: _recipe_image_url(row['image_url'], source='10000recipe') for row in rows}
    for candidate in missing:
        candidate['image_url'] = images.get(candidate['recipe_ref']['id'])


class RecipeCatalogUnavailable(ValueError):
    pass


def recommendation_recipes(repo, req, stock_ids, only_recipe_id, *, release=None, available_stock_ids=None):
    ids = [only_recipe_id] if isinstance(only_recipe_id, str) else only_recipe_id
    if recipe_source() != '10000recipe':
        return repo.recipes(ids=ids, release=release) if release else repo.recipes(ids=ids)
    release = release or repo.release()
    if not release:
        raise RecipeCatalogUnavailable('만개의레시피 카탈로그 승인과 활성 릴리스가 필요해요.')
    demo_ids = os.getenv('KINI_DEMO_RECIPE_IDS', '').strip()
    allowed = list(dict.fromkeys(value.strip() for value in demo_ids.split(',') if value.strip())) if demo_ids else None
    if allowed is not None and (not allowed or len(allowed) > MANRE_CANDIDATE_LIMIT or
                                not all(value.startswith('10000recipe:') and value.removeprefix('10000recipe:').isdigit()
                                        for value in allowed)):
        raise RecipeCatalogUnavailable('시연 레시피 ID 설정을 확인해 주세요.')
    if ids is not None:
        return repo.recipes(ids=ids if allowed is None else [value for value in ids if value in allowed],release=release)
    return repo.recipes(ids=allowed, term=req.get('desired_menu') or '', max_minutes=req.get('cook_time_limit_minutes'),
                        limit=MANRE_CANDIDATE_LIMIT if allowed is not None else None,
                        stock_ids=stock_ids if allowed is not None else (), search=allowed is None,
                        available_stock_ids=available_stock_ids if allowed is None else None,
                        release=release,required_names=req.get('required_ingredients',()),cuisine=req.get('cuisine'))


def _stock_index(stock, today=None):
    """Build once per ranking pass. Revalidation always reads new inventory."""
    today=today or kst_today()
    quantities=defaultdict(float); priorities=[]
    for item in stock:
        if number(item.get('quantity')) is None or item['quantity']<=0: continue
        if item.get('expires_on') and date.fromisoformat(str(item['expires_on'])) < today:
            continue  # Stored expiry can exclude stock, but NEVER sets priority.
        weight=recommendation_grams(item)
        if item.get('ingredient_id') and weight is not None:
            quantities[item['ingredient_id']]+=weight
        if item.get('ingredient_id'):
            priorities.append((item['ingredient_id'], storage_priority(item,today)))
    return dict(quantities), {iid for iid, _ in priorities}, priorities


def stock_for(recipe, stock, servings, *, today=None, storage_catalog=None, stock_index=None):
    """Assume ambient ingredients are on hand; verify refrigerated/frozen stock."""
    quantities, matched, priorities = stock_index if stock_index is not None else _stock_index(stock,today)
    requirements=defaultdict(float); pending=False; ids=set()
    scale=servings/recipe['servings'] if recipe['servings'] and recipe['servings']>0 else None
    for ingredient in recipe['ingredients']:
        iid,weight=ingredient['ingredient_id'],ingredient['quantity_g']
        if storage_catalog is not None:
            storage_type=storage_catalog.get(iid, {}).get('storage_type')
            if (ingredient.get('mapping_status') in UNCONFIRMED_LINKS
                    or storage_type not in COLD_STORAGE_TYPES | {'ambient'}):
                pending=True
                continue
            if storage_type == 'ambient':
                continue
        if iid: ids.add(iid)
        if not iid or weight is None or scale is None:
            pending=True
        else: requirements[iid]+=weight*scale
    missing=[{'ingredient_id':iid,'missing_g':round(max(0,g-quantities.get(iid,0)),3)}
        for iid,g in requirements.items() if quantities.get(iid,0)<g]
    ages=[priority for iid,priority in priorities if iid in ids]
    status='unverified' if pending or not recipe['ingredients'] else 'purchase_required' if missing else 'complete'
    return {'status':status,'missing':missing,'matched':len(ids & matched),'storage':ages,
        'storage_age_days':max((a['ranking_days'] for a in ages),default=0)}


def fiber_from_ingredients(recipe, ingredients):
    """Only a complete gram/serving calculation can supply missing recipe fiber."""
    direct = number(recipe['nutrition'].get('fiber_g'))
    basis = recipe.get('nutrition_basis', {})
    if direct is not None and basis.get('unit') == 'serving' and number(basis.get('amount')):
        return direct / basis['amount']
    servings=recipe['servings']
    if not servings or not recipe['ingredients']: return None
    grams=0.0
    for line in recipe['ingredients']:
        row=ingredients.get(line['ingredient_id'])
        if (not row or number(line.get('quantity_g')) is None
                or line.get('mapping_status') in {'연결 확인 필요','기존 연결 확인 필요','unreviewed','pending'}): return None
        facts,basis,unit=nutrients(row['nutrition'])
        if not basis or unit!='g' or facts['fiber_g'] is None: return None
        grams+=line['quantity_g']/basis*facts['fiber_g']
    return round(grams/servings,3)


def allergy_key(label):
    return ''.join(unicodedata.normalize('NFKC', label).casefold().split())


def mentioned_allergies(recipe, ingredients, terms):
    """Find positive matches in available recipe evidence for exclusion only."""
    # A dish title (e.g. "새우 없는 볶음밥") is not an ingredient declaration.
    labels = [recipe.get('ingredients_text')]
    for line in recipe['ingredients']:
        labels.extend((line['name'], line.get('original_text'), ingredients.get(line['ingredient_id'], {}).get('name')))
    searchable = [allergy_key(label) for label in labels if isinstance(label, str)]
    from .allergen_terms import positive_match
    return [label for label, key in terms.items() if key and positive_match(label,searchable)]


def expand_recommendations(result, candidates, limit):
    if limit is None or result['status'] != 'recommendations_available':
        return result
    selection = result['recommendations'][:limit]
    selected_ids = {candidate['recipe_id'] for candidate in selection}
    remaining = [candidate for candidate in candidates if candidate['recipe_id'] not in selected_ids]
    for candidate in remaining[:limit - len(selection)]:
        if candidate['ranking_facts']['disliked_matches']:
            candidate = {**candidate, 'requires_confirmation': True, 'data_quality': 'confirmation_required',
                         'warnings': [*candidate['warnings'], '등록된 비선호 재료가 포함된 후보입니다.']}
        selection.append(candidate)
    result['recommendations'] = selection
    warnings = {warning for candidate in selection for warning in candidate['warnings']}
    result['warnings'] = sorted(warnings.union(result['warnings']))
    if any(candidate['requires_confirmation'] for candidate in selection):
        result.update(requires_confirmation=True, data_quality='confirmation_required')
    return result


def recommend(repo, req, *, ranker=None, only_recipe_id=None, include_allergy_review=False,
              result_limit=None, revalidate_only=False, recheck_ingredient_ids=None):
    from .ai.private_ranking import profile_goal_codes
    from .lg_kini_cooking import ingredient_based_recipes
    from .recommendation_progress import report
    # Revalidation has its own stage; it must not look like an initial search.
    if ranker is None: report('candidate_loading')
    release = memory = recipes = None
    selected_ids = {only_recipe_id} if isinstance(only_recipe_id,str) else set(only_recipe_id or ())
    batched = hasattr(repo, 'recommendation_inputs') and hasattr(repo.db, 'read_batch')
    # Explicit demo allow-lists always go through recommendation_recipes.
    if (batched and revalidate_only and selected_ids and recheck_ingredient_ids is not None
            and not os.getenv('KINI_DEMO_RECIPE_IDS', '').strip()):
        people, stock, recipes, ingredients = repo.revalidation_inputs(
            req['participant_ids'], sorted(selected_ids), recheck_ingredient_ids)
    elif batched:
        people, stock, release, memory = repo.recommendation_inputs(
            req['participant_ids'], revalidate_only=revalidate_only, today=kst_today())
    else:
        people = repo.members(req['participant_ids'])
        stock = repo.inventory()
    if not people: raise ValueError('참여자를 선택해 주세요.')
    taste_profiles = [person for person in people if any(person.get(key) for key in
                     ('spiciness', 'saltiness', 'sweetness', 'meal_styles'))]
    allergies = {label: allergy_key(label) for person in people for label in person['allergies']
                 if isinstance(label, str)}
    stock_index = _stock_index(stock)
    if recipes is None:
        stock_ids = sorted({item['ingredient_id'] for item in stock if item.get('ingredient_id') is not None})
        # Only broad, no-purchase searches need the SQL prefilter.
        available_stock_ids = None
        if not req.get('purchase_allowed') and not include_allergy_review:
            available_stock_ids = sorted(iid for iid, grams in stock_index[0].items() if grams > 0)
        recipes = recommendation_recipes(repo, req, stock_ids, only_recipe_id, release=release,
                                         available_stock_ids=available_stock_ids)
        ingredients = repo.ingredients(include_images=False, ids=sorted(recipe_ingredient_ids(recipes)),
                                       ranking=not revalidate_only, preview=revalidate_only)
    # Revalidation compares current safety, stock, recipe and nutrition facts.
    # Meal-history scores only affect ranking and were already calculated for
    # the selected candidates; loading the full history twice can exhaust the
    # request deadline without changing any compared field.
    if revalidate_only:
        memory = {'directions':[], 'recent_recipe_counts':{}, 'ingredient_counts':{}, 'learned':[], 'participants':[]}
    elif memory is None:
        memory = weekly_memory(repo, people)
    candidates,excluded=[],[]
    preferences = req.get('ranking_preferences', [])
    preference_scores = {}
    if ranker is None: report('candidate_filtering')
    desired = canonical(req['desired_menu']) if req.get('desired_menu') else None
    excluded_terms = [canonical(t) for t in req.get('excluded_ingredients',[])]
    # The recipe feed mixes 계란 and 달걀, sometimes only in the original line.
    # Apply this only to this request's exclusions, never to a member's profile.
    exclude_egg = any(t in {'계란','달걀'} for t in excluded_terms)
    if revalidate_only:
        from .pre_cooking_preparation import preview_scope, source_preview
        scope = preview_scope(people, stock)
    for recipe in ingredient_based_recipes(recipes, ingredients):
        if recipe.get('_adaptation_draft'):continue  # Select through the source's reviewed-change flow only.
        if only_recipe_id is not None and recipe['id'] not in selected_ids: continue
        if recipe['id'] in req.get('excluded_catalog_recipe_ids',[]): continue
        if desired and desired not in canonical(recipe['name']): continue
        conflicts = mentioned_allergies(recipe, ingredients, allergies) if allergies else []
        # Keep conflicting menus for replacement review, outside the ranked
        # recommendations. Other hard conditions still apply to both lists.
        reasons = []
        if recipe.get('servings_status') == 'needs_review':
            reasons.append('레시피 인분·재료량 재검토 필요')
        names=[i['name'] for i in recipe['ingredients'] if isinstance(i['name'],str)]
        nutrition=dict(recipe['nutrition']); basis=recipe['nutrition_basis']
        if basis['unit']!='serving' or not basis['amount']:
            reasons.append('레시피 영양의 1인분 기준 확인 필요')
        else:
            nutrition={k:(v/basis['amount'] if v is not None else None) for k,v in nutrition.items()}
        if req.get('cuisine') and recipe.get('cuisine') and recipe['cuisine'] != req['cuisine']:
            reasons.append('요청한 음식 유형과 분류가 다름')
        elif not matches_cuisine(recipe['name'], req.get('cuisine')):
            reasons.append('요청한 음식 유형 확인 필요')
        required=missing_required(req['required_ingredients'],names) if req.get('required_ingredients') else []
        if required: reasons.append('필수 재료 확인 불가: '+', '.join(required))
        featured=featured_ingredient_evidence(recipe['name'],recipe.get('role_ingredients',recipe['ingredients']),req['featured_ingredients']) if req.get('featured_ingredients') else []
        if req.get('featured_ingredients') and not featured:
            reasons.append('주재료 근거 확인 불가: '+', '.join(req['featured_ingredients']))
        if not recipe.get('_instructions_available', bool(recipe['steps'])) or not names:
            reasons.append('재료 또는 조리 단계 확인 필요')
        priority=meal_priority(recipe['category'], req, recipe['name'])
        if priority == 3:
            reasons.append('일반 식사 대신 제공할 수 없는 간식·음료·양념 분류')
        core=('energy_kcal','protein_g','carbohydrate_g','fat_g','sodium_mg')
        if any(nutrition[k] is None for k in core): reasons.append('필수 영양값 확인 필요')
        if nutrition.get('energy_kcal') is not None and nutrition['energy_kcal']<=0: reasons.append('열량 확인 필요')
        if all(nutrition[k] is not None for k in core):
            if 4*(nutrition['protein_g']+nutrition['carbohydrate_g'])+9*nutrition['fat_g']>nutrition['energy_kcal']*2+50:
                reasons.append('영양값 일관성 확인 필요')
        text=canonical(' '.join(names))
        if any(t in text for t in excluded_terms) or (
                exclude_egg and mentioned_allergies(recipe, ingredients, {'달걀':'달걀'})):
            reasons.append('사용자 제외 재료')
        for person in people:
            if person['allergy_status']=='unknown': reasons.append(ALLERGY_STATUS_UNKNOWN_REASON)
            for limit in person['constraints']:
                if not isinstance(limit,dict): reasons.append('섭취 제한 형식 확인 필요'); continue
                kind,value=limit.get('kind'),limit.get('value')
                if kind=='excluded_ingredient':
                    if not isinstance(value,str) or canonical(value) in text: reasons.append('등록된 섭취 제한 재료')
                elif kind=='meal_sodium_max_mg':
                    try: ceiling=float(value)
                    except (ValueError,TypeError): ceiling=0
                    if (recipe.get('nutrition_status') == 'estimated' or not math.isfinite(ceiling) or ceiling<=0
                            or nutrition.get('sodium_mg') is None or nutrition['sodium_mg']>ceiling):
                        reasons.append('식사 나트륨 상한 확인 또는 초과')
                else: reasons.append('지원하지 않는 필수 섭취 제한')
        minutes=recipe['cook_time_minutes']
        if minutes is None: reasons.append('조리 시간 확인 필요')
        elif req.get('cook_time_limit_minutes') and minutes>req['cook_time_limit_minutes']: reasons.append('조리 시간 초과')
        if not reasons or not req.get('purchase_allowed'):
            inventory=stock_for(recipe,stock,len(people),storage_catalog=ingredients,stock_index=stock_index)
        if not req.get('purchase_allowed') and inventory['status']!='complete': reasons.append('구매 불가: 보유 중량·레시피 인분 확인 필요')
        if reasons:
            entry = {'catalog_recipe_id':recipe['id'],'name':recipe['name'],'reasons':sorted(set(reasons))}
            if conflicts:
                entry['allergen_conflicts'] = conflicts
            excluded.append(entry)
            continue
        if nutrition.get('fiber_g') is None and recipe.get('nutrition_status') != 'estimated':
            nutrition['fiber_g']=fiber_from_ingredients(recipe,ingredients)
        dislikes=sum(canonical(p['value']) in text for person in people for p in person['preferences']
            if isinstance(p,dict) and p.get('kind')=='dislike' and isinstance(p.get('value'),str))
        likes=sum(canonical(p['value']) in text for person in people for p in person['preferences']
            if isinstance(p,dict) and p.get('kind')=='like' and isinstance(p.get('value'),str))
        facts=candidate_memory(memory,nutrition,names,recipe_id=recipe_key(reference(recipe)),people=people)
        facts.update(disliked_matches=dislikes,liked_matches=likes,inventory_matches=inventory['matched'],
            taste_fit_score=recipe_taste_score(recipe, ingredients, taste_profiles),
            ingredient_preference_score=ingredient_preference_score(names,req.get('ingredient_preferences',[])),
            storage_age_days=inventory['storage_age_days'],history_known=bool(memory['recent_recipe_counts']),
            menu_role=menu_role(recipe['category'],recipe['name']))
        warnings=[]
        if recipe.get('nutrition_status')=='unconfirmed_reference_scenario':
            warnings.append('영양 수치는 미확정 식품·분량을 가정한 참고값입니다. 실제 변경안 확인 후 다시 계산합니다.')
        elif recipe.get('nutrition_status') == 'estimated':
            warnings.append('레시피 영양은 재료와 분량을 바탕으로 추정한 참고값입니다.')
        if recipe.get('servings_status') == 'estimated': warnings.append('재료량 기반 추정 인분입니다.')
        if recipe['cook_time_status']=='estimated': warnings.append('DB에 등록된 추정 조리 시간입니다.')
        if nutrition['fiber_g'] is None: warnings.append('식이섬유 값 또는 전체 재료 환산이 없어 식이섬유 비교는 보류합니다.')
        if inventory['status']!='complete': warnings.append('인분·보유 중량 확인이 필요합니다.')
        if allergies: warnings.append('실제 사용할 제품의 알레르기 성분표와 교차접촉 표시를 확인해 주세요.')
        if conflicts: warnings.append('알레르기 충돌 재료가 있어요. 재료를 대체하거나 다른 메뉴를 선택해 주세요.')
        if preferences:
            preference_scores[recipe['id']] = menu_preference_score(recipe, nutrition, minutes, preferences)
        candidates.append({'recipe_id':recipe['id'],'catalog_recipe_id':recipe['id'],'catalog_release_id':recipe['release_id'],
            'can_start_cooking':not bool(conflicts), 'allergen_conflicts':conflicts,
            '_meal_priority':priority,
            'candidate_key':'catalog:'+recipe['id'],'recipe_ref':reference(recipe),'name':recipe['name'],
            'image_url':_recipe_image_url(recipe.get('image_url'), source=recipe.get('catalog_source','mfds_recipe')),
            'cook_time_minutes':minutes,'cook_time_status':recipe['cook_time_status'],
            'nutrition_per_serving':nutrition,'ingredients_text':recipe['ingredients_text'],
            'nutrition_status':recipe.get('nutrition_status','published'),
            'ingredients':recipe['ingredients'],'steps':recipe['steps'],'servings':recipe['servings'],
            **{k:recipe.get(k) for k in ('servings_status','estimated_weight_per_serving_g','weight_estimate_status','weight_estimate_confidence','weight_estimate_basis')},
            'stock_status':inventory['status'],'purchase_missing_g':None,'inventory_usage':[],
            'storage_priority':inventory['storage'],'required_ingredients_verified':True,'ranking_facts':facts,
            'featured_ingredient_evidence':featured,
            'warnings':warnings,'requires_confirmation':bool(warnings),'data_quality':'confirmation_required' if warnings else 'verified',
            'adjustments':[],'scores':{},'personalization_score':0,'source':reference(recipe)})
        if revalidate_only and not conflicts:
            preview = source_preview(recipe, ingredients, scope, candidates[-1])
            if preview:
                candidates[-1]['source_preview'] = preview
    goals=set().union(*(profile_goal_codes(p) for p in people))
    focus=list(req.get('nutrition_focus',[]))
    goal_focus={'protein_management':'higher_protein','fiber_intake':'higher_fiber',
        'sodium_management':'lower_sodium','sodium_awareness':'lower_sodium',
        'carbohydrate_control':'lower_carbohydrate','carbohydrate_awareness':'lower_carbohydrate'}
    focus.extend(v for k,v in goal_focus.items() if k in goals and v not in focus)
    def preference_order(c):
        return (c['ranking_facts']['disliked_matches'], -preference_scores.get(c['recipe_id'], 0))

    candidates.sort(key=lambda c:(c['_meal_priority'],*preference_order(c),
        -c['ranking_facts']['ingredient_preference_score'],
        -focus_score(c['nutrition_per_serving'],focus) if focus else 0,
        -c['ranking_facts']['weekly_fit_score'],-c['ranking_facts']['taste_fit_score'],-c['ranking_facts']['learned_preference_score'],
        -c['ranking_facts']['storage_age_days'],0 if c['ranking_facts'].get('recurring_weekly') else c['ranking_facts']['recent_meals_7d'],
        -c['ranking_facts']['liked_matches'],c['candidate_key']))
    review=[c for c in candidates if c['can_start_cooking'] is False][:4]
    candidates=[c for c in candidates if c['can_start_cooking'] is not False]
    if candidates:
        # The external ranker must not reintroduce a lower meal-suitability tier.
        best=candidates[0]['_meal_priority']
        candidates=[c for c in candidates if c['_meal_priority']==best]
    # Search projections contain no executable instructions. Hydrate only the
    # visible candidate pool, retaining the same active release references.
    visible=[*candidates[:max(4,result_limit or 0)],*review]
    if visible and any('_instructions_available' in r for r in recipes):
        details={r['id']:r for r in repo.recipes(ids=[c['recipe_id'] for c in visible])}
        for candidate in visible:
            detail=details.get(candidate['recipe_id'])
            if not detail or reference(detail)!=candidate['recipe_ref'] or not detail['steps']:
                raise RecipeCatalogUnavailable('추천 후보의 조리법과 활성 릴리스를 다시 확인해 주세요.')
            candidate['steps']=detail['steps']
    for candidate in [*candidates,*review]:
        candidate.pop('_meal_priority',None)
    shortlist = candidates[:(result_limit or 4) if ranker else 4]
    # Keep the explicit preference ahead of general ranking. Let the model
    # break ties, without sending preference text or adding a second call.
    if preferences and not ranker and len(shortlist)==4 and preference_order(shortlist[0]) < preference_order(shortlist[3]):
        shortlist = shortlist[:3]
    result={'status':'recommendations_available' if candidates else 'no_safe_recommendation',
        'recommendations':shortlist,'excluded':excluded,'excluded_candidates':excluded,
        'participant_ids':req['participant_ids'],'profile_snapshot':people,'weekly_memory':memory,
        'weekly_nutrition_directions':memory['directions'],'rules_version':'lg-kini-v2.4-member-tastes',
        'allergy_review_candidates':review,
        'warnings':sorted({w for c in [*shortlist,*review] for w in c['warnings']}
            | ({'요청한 음식 유형과 나머지 조건을 만족하는 메뉴가 없어요. 조건을 완화할지 확인해 주세요.'}
               if req.get('cuisine') and not candidates else set())),
        'requires_confirmation':any(c['requires_confirmation'] for c in [*shortlist,*review]),
        'data_quality':'confirmation_required','ranking_source':'pending_langchain'}
    if not candidates and req.get('featured_ingredients'):
        result['message']='주재료 근거와 현재 조건을 함께 충족하는 메뉴를 찾지 못했어요. 조건과 재료 정보를 확인해 주세요.'
    elif not candidates and any('일반 식사 대신 제공할 수 없는 간식·음료·양념 분류' in row['reasons'] for row in excluded):
        result['message']='현재 조건을 만족하는 식사 메뉴가 없어요. 조리 시간과 재료·구매 조건을 확인해 주세요.'
    if review and not candidates:
        result['message']='현재 조건으로 원본 조리 가능한 메뉴가 없어요. 대체 검토용 메뉴에서 재료 변경을 검토해 주세요.'
    if ranker: return ranker(req,result) if candidates else result
    from flask import current_app,has_app_context
    mode=current_app.config.get('B_AI_MODE') if has_app_context() else os.getenv('KINI_B_AI_MODE')
    if (has_app_context() and current_app.config.get('B_RULES_ONLY') is True) or mode=='rules-only':
        result.update(recommendations=candidates[:3],ranking_source='rules_only',ai_mode='rules-only',ai_status='disabled')
        return expand_recommendations(result,candidates,result_limit)
    if not candidates:
        result['ranking_source']='local_filter'
        return result
    if mode!='real':
        # Legacy synthetic modes must never accidentally create a real
        # LangChain/OpenAI client when only the DB contract flag was changed.
        result.update(status='api_error',recommendations=[],ai_error_code='v2_ai_mode_not_configured',
            message='새 DB의 AI 실행 모드를 확인해 주세요. 기존 메뉴는 유지됩니다.')
        return result
    from .ai.recommendation_chain import _rank_with_langchain
    # Catalog selectors, ingredient preferences and menu text are consumed locally above.
    # Keep user-entered menu text out of the privacy gate and external ranker.
    ranking_request={k:v for k,v in req.items() if k not in
                     {'inventory_recipe_external_id','ingredient_preferences','desired_menu','ranking_preferences'}}
    ranked=_rank_with_langchain(ranking_request,result)
    if preferences and ranked['status']=='recommendations_available':
        ranked['recommendations'].sort(key=preference_order)
        order={c['recipe_id']:i for i,c in enumerate(ranked['recommendations'])}
        ranked.get('ai_explanation',{}).get('candidate_explanations',[]).sort(key=lambda e:order[e['recipe_id']])
    ranked['allergy_review_candidates']=review
    return expand_recommendations(ranked,candidates,result_limit)
