"""Search first, attach real catalog leads and explicit pending states.

No search/model result is silently promoted into an approved food mapping.
"""
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import re

from .family_meals import context_for_request, inspect_payload, NUTRIENTS, number
from .ai.family_meal_schema import DiscoveredSubstitutes, SubstitutionSearchPlan
from .ai.privacy_gateway import _contains_forbidden
from .public_catalog import service, PublicCatalog
from .substitution_search import TavilyPublicFoodSearch, PublicEvidenceCache, SearchUnavailable, approved_url
from .integrations.cache import CacheUnavailable
from .recipe_combinations import CombinationIndex, canonical, core_combination


def excerpt(value, byte_limit, *, culinary=False):
    if culinary:
        match=re.search(r'대체|대신|substitut|replace|alternative',value,re.I)
        if match: value=value[max(0,match.start()-30):]
    return value.encode('utf-8')[:byte_limit].decode('utf-8',errors='ignore')


def cache_json(cache,key):
    try:
        value=cache.get(key)
        return json.loads(value) if value else None
    except (CacheUnavailable,ValueError,TypeError):
        return None


def fingerprint(value):
    return hashlib.sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()).hexdigest()


def clearance_key(payload,inspector):
    # Only a short-lived hash/boolean is saved, never the payload or any family
    # vector. Changed content, local guard code, inspector policy/model or prompt
    # invalidates the exact-payload privacy handoff between bounded requests.
    directory=Path(__file__).resolve().parent
    policy=hashlib.sha256((directory/'family_meals.py').read_bytes()+
        (directory/'ai/runtime_inspector.py').read_bytes()+Path(__file__).read_bytes()).hexdigest()
    return 'kini:v1:privacy-handoff:'+fingerprint([payload,policy,getattr(inspector,'model',type(inspector).__name__)])


def validate_participants(db,obj):
    from .lg_kini_repository import enabled,Repository
    if enabled():
        Repository(db,obj.household_id).members(obj.participant_ids)
        return
    ids=obj.participant_ids
    if not ids or len(ids)>8:raise ValueError('참여자는 해당 가구의 구성원이어야 합니다.')
    placeholders=','.join('?' for _ in ids)
    rows=db.execute(f'SELECT id FROM members WHERE household_id=? AND id IN ({placeholders})',
        (obj.household_id,*ids)).fetchall()
    if len(rows)!=len(ids):raise ValueError('참여자는 해당 가구의 구성원이어야 합니다.')


def current_restrictions(db,ids):
    """Fresh per-request restrictions; never put family facts in shared caches."""
    from .lg_kini_repository import enabled,obj as json_obj
    if enabled():
        # validate_participants has already checked the household. The scoped
        # connection additionally binds account_id, never query UUIDs globally.
        account_id=getattr(db,'lg_account_id',None)
        if account_id is None: raise PermissionError('가구 범위가 필요합니다.')
        from .lg_kini_repository import Repository
        people=Repository(db,account_id).members(ids)
        if any(p['allergy_status']=='unknown' for p in people): raise ValueError('알레르기 확인이 필요합니다.')
        return {str(t).replace(' ','').casefold() for p in people for t in
            [*p['allergies'],*(c['value'] for c in p['constraints'] if c['kind']=='excluded_ingredient')] if t}
    placeholders=','.join('?' for _ in ids)
    terms={r[0] for r in db.execute(f'SELECT ingredient FROM member_allergies WHERE member_id IN ({placeholders})',tuple(ids))}
    terms.update(r[0] for r in db.execute(f'''SELECT value FROM member_health_constraints
        WHERE kind='excluded_ingredient' AND member_id IN ({placeholders})''',tuple(ids)))
    if terms:
        values=tuple(terms);marks=','.join('?' for _ in values)
        terms.update(r[0] for r in db.execute(f'SELECT alias FROM allergen_aliases WHERE allergen_code IN ({marks})',values))
    return {term.replace(' ','').casefold() for term in terms if term}


def conflicts(terms,names):
    normalized=[str(name).replace(' ','').casefold() for name in names]
    return any(term in name for term in terms for name in normalized)


def workflow_catalog(catalog,cache):
    # Disposable B workers lose process-local caches. Reuse only validated,
    # published PUBLIC rows; read() still checks active rights/release/version
    # on every request. Preserve explicitly disabled/Redis cache policies.
    if isinstance(catalog,PublicCatalog) and catalog.cache.backend=='memory':
        return type(catalog)(cache=cache,ttl=catalog.ttl,jitter=catalog.jitter,stats=catalog.stats)
    return catalog


def proposal_payload(context,goal,plan,sources):
    # The inspected plan already identified the original food, its cooking role
    # and retained main ingredient. Don't resend a long recipe transcript to
    # discover one substitute. Full recipe/constraints stay local for checks.
    focused=[plan.source_term]
    if plan.retained_core_term:focused.append(plan.retained_core_term)
    return {'schema_version':'substitution-discovery-v1','goal':goal,
        'meal':{'recipe_title':excerpt(context['wire']['recipe_title'],90),
            'ingredients_text':', '.join(focused),'steps':[]},
        'search_intent':plan.model_dump(),
        'evidence':[{k:s[k] for k in ('source_code','title','snippet')} for s in sources]}


def discover(db, obj, inspector, planner, search=None, cache=None):
    validate_participants(db,obj)
    cache=cache if cache is not None else PublicEvidenceCache()
    catalog=workflow_catalog(service(),cache)
    context = context_for_request(db, obj,catalog=catalog)
    combinations=None;restrictions=None
    searcher=search or TavilyPublicFoodSearch()
    # A missing DB co-use record must not prevent external recipe research.
    source = None
    if obj.source_ingredient_id is not None:
        source = next((e for e in context['ingredients'] if e['ingredient_id'] == obj.source_ingredient_id), None)
        if source is None: raise ValueError('해당 메뉴의 재료를 선택해 주세요.')
    # No family vectors, age/BMI, restrictions or raw request text enter Tavily.
    search_payload={'schema_version':'substitution-discovery-v1','purpose':'public_search_plan','goal':obj.goal,
        'meal':{'recipe_title':context['wire']['recipe_title'],
            'ingredients_text':excerpt(context['wire']['ingredients_text'],1000),
            'public_ingredients':[e['public_title'] for e in context['ingredients']],
            'specific_source':source['public_title'] if source else None}}
    plan_key='kini:v3:public:substitution-plan:'+fingerprint(search_payload)
    stored=cache_json(cache,plan_key)
    plan=SubstitutionSearchPlan.model_validate(stored) if stored else None
    if obj.stage=='plan' and plan is None:
        inspect_payload(search_payload,inspector)
        raw,_=planner.substitution_search_plan(deepcopy(search_payload))
        plan=SubstitutionSearchPlan.model_validate(raw)
    if plan is None:
        return {'status':'search_plan_required','candidates':[],'sources':[],
            'message':'대체할 재료를 먼저 확인해 주세요.'}
    public_terms=context['wire']['ingredients_text']+' '+ ' '.join(e['public_title'] for e in context['ingredients'])
    if (plan.source_term not in public_terms or
        (source and plan.source_term not in source['public_title']) or
        (plan.dish_term is not None and plan.dish_term not in context['wire']['recipe_title'])):
        raise ValueError('invented_search_plan_term')
    if plan.retained_core_term is not None:
        from .recipe_combinations import context_ingredients, NON_ANCHORS
        anchor=canonical(plan.retained_core_term)
        if (plan.retained_core_term not in public_terms or anchor not in context_ingredients(context).names
            or anchor in NON_ANCHORS or anchor==canonical(plan.source_term)):
            raise ValueError('invented_search_plan_term')
        context['retained_core_term']=plan.retained_core_term
    if obj.stage=='plan':
        try:
            cache.set(plan_key,json.dumps(plan.model_dump(),ensure_ascii=False).encode(),86400)
        except CacheUnavailable:
            raise SearchUnavailable('preparation_cache_unavailable') from None
        if cache_json(cache,plan_key) is None: raise SearchUnavailable('preparation_cache_unavailable')
    title=plan.dish_term or plan.source_term
    ingredient=plan.source_term if plan.dish_term else None
    options={'candidate_term':plan.candidate_search_term,'anchor_term':plan.retained_core_term} if plan.candidate_search_term else {}
    if obj.stage=='plan':
        found=searcher.discover(title,ingredient,inspector,cache_only=True,**options) if isinstance(searcher,TavilyPublicFoodSearch) else None
        if found is None:
            return {'status':'search_plan_ready','candidates':[],'sources':[],
                'search_plan':plan.model_dump(),'message':'대체할 재료와 조리 역할을 확인했습니다.'}
    else:found=searcher.discover(title,ingredient,inspector,**options)
    sources = []
    for item in found.get('sources', [])[:3]:
        if approved_url(item.get('url')):
            sources.append({'source_code': f'source_{len(sources)+1}', 'url': item['url'],
                'title': excerpt(item['title'],100), 'snippet': excerpt(item['snippet'],350,culinary=True)})
    if not sources:
        return {'status':'no_evidence_candidates', 'candidates':[], 'sources':[],
            'message':'확인 가능한 검색 근거를 찾지 못했습니다. 조리안은 유지됩니다.'}
    if obj.stage in {'plan','evidence'} or found.get('evidence_cache')=='miss':
        return {'status':'evidence_ready','candidates':[],'sources':sources,
            'inspection_ready_sources':[i for i,source in enumerate(sources)
                if cache_json(cache,clearance_key(proposal_payload(context,obj.goal,plan,[source]),inspector))=={'approved':True}],
            'evidence_cache':found.get('evidence_cache','not_available'),
            'message':'공개 검색 근거를 확보했습니다. 다음 단계에서 대체 제안과 DB 영양 후보를 확인합니다.'}
    # Each distinct document is a separate bounded analysis request, not a retry
    # of a failed provider call. B's existing per-request wall limit stays intact.
    sources=sources[obj.source_index:obj.source_index+1]
    if not sources:
        return {'status':'no_evidence_candidates','candidates':[],'sources':[],
            'message':'이 검색 근거에서는 대체 제안을 확인하지 못했습니다.'}
    # Candidate discovery needs cooking context, not the meal's nutrient vector
    # or serving data. Keep only bounded public fields before required inspection.
    payload=proposal_payload(context,obj.goal,plan,sources)
    handoff=clearance_key(payload,inspector)
    # A rejected untrusted document is removed, never retried or forwarded.
    # Every remaining complete excerpt is inspected. Inspector outages remain
    # terminal; only explicit content rejection excludes an individual source.
    if obj.stage=='prepare':
        if cache_json(cache,handoff)=={'approved':True}:
            return {'status':'proposal_ready','candidates':[],'sources':sources,
                'inspection_cache':'hit','message':'동일한 공개 전송 내용의 유효한 개인정보 검사를 확인했습니다.'}
        try:
            inspect_payload(payload,inspector)
        except ValueError:
            return {'status':'no_evidence_candidates','candidates':[],'sources':[],
                'rejection_code':'privacy_inspection_rejected',
                'message':'개인정보 검사를 통과한 공개 근거가 부족합니다. 기존 메뉴는 유지됩니다.'}
        try: cache.set(handoff,b'{"approved":true}',300)
        except CacheUnavailable: raise SearchUnavailable('preparation_cache_unavailable') from None
        if cache_json(cache,handoff)!={'approved':True}: raise SearchUnavailable('preparation_cache_unavailable')
        return {'status':'proposal_ready','candidates':[],'sources':sources,
            'message':'공개 근거의 전송 검사를 마쳤습니다.'}
    if cache_json(cache,handoff)!={'approved':True}:
        return {'status':'inspection_required','candidates':[],'sources':[],
            'message':'전송할 정보가 바뀌었거나 검사가 만료됐습니다. 다시 조회해 주세요.'}
    policy=fingerprint([hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        hashlib.sha256((Path(__file__).resolve().parent/'ai/langchain_ranker.py').read_bytes()).hexdigest(),
        (Path(__file__).resolve().parents[1]/'prompts/discover_substitutions.md').read_text(encoding='utf-8'),
        os.getenv('OPENAI_RECOMMENDATION_MODEL','')])
    analysis_key='kini:v1:public:substitution-analysis:'+fingerprint([payload,policy])
    proposals_key='kini:v3:public:combination-proposals:'+fingerprint([payload,policy,obj.household_id,sorted(obj.participant_ids)])
    analysis_cached=False
    if obj.stage=='verify':
        raw=cache_json(cache,proposals_key)
        if raw is None:
            return {'status':'proposal_required','candidates':[],'sources':[],
                'message':'대체 후보가 만료됐습니다. 다시 조회해 주세요.'}
    else:
        raw=cache_json(cache,analysis_key)
        analysis_cached=raw is not None
        if raw is None:raw, _ = planner.discover_substitutions(deepcopy(payload))
    output = DiscoveredSubstitutes.model_validate(raw)
    evidence = {s['source_code']:s for s in sources}
    recipe_terms = context['wire']['ingredients_text'] + ' ' + ' '.join(e['public_title'] for e in context['ingredients'])
    results, identities = [], set()
    discarded=0; pending=[];public_analysis=[]
    for candidate_index,candidate in enumerate(output.candidates):
        if obj.stage=='verify' and candidate_index!=obj.candidate_index: continue
        identity = (candidate.source_term, candidate.target_term)
        if identity in identities:
            discarded+=1; continue
        identities.add(identity)
        if (candidate.source_term not in recipe_terms or not set(candidate.evidence_codes) <= set(evidence)
            or not (candidate.source_term in plan.source_term or plan.source_term in candidate.source_term)):
            discarded+=1; continue
        citations = [evidence[c] for c in dict.fromkeys(candidate.evidence_codes)]
        if not any(candidate.target_term in s['title'] + ' ' + s['snippet'] for s in citations):
            discarded+=1; continue
        # Known conflicts are excluded. Absence of a match never means clearance.
        terms=list(dict.fromkeys([candidate.target_term,*candidate.catalog_search_terms]))
        if any(not 1<=len(t)<=80 or not re.fullmatch(r'[가-힣A-Za-z0-9\s,()·/\-]+',t)
               or _contains_forbidden({'food_term':t}) for t in terms):
            discarded+=1; continue
        public_analysis.append(candidate.model_dump())
        if restrictions is None:restrictions=current_restrictions(db,obj.participant_ids)
        if conflicts(restrictions,terms): continue
        core=core_combination(context,source_term=candidate.source_term,target_term=candidate.target_term)
        target=canonical(candidate.target_term)
        anchor=next((n for n in core['matched_ingredients'] if n!=target),None)
        cached_support=(searcher.verify_combination(core['dish_family'],target,anchor,inspector,cache_only=True)
            if core['search_eligible'] and anchor and isinstance(searcher,TavilyPublicFoodSearch) else None)
        if cached_support is not None and cached_support['supported']:
            # Recheck all cached source excerpts now. An adequate external
            # corpus is already a valid proof; don't also scan all DB recipes.
            support={**cached_support,'db_support_checked':False,'db_other_recipe_count':None,
                'ingredient_parsing_complete':core['ingredient_parsing_complete']}
        else:
            if combinations is None:combinations=CombinationIndex(db)
            support=combinations.check(context,source_term=candidate.source_term,target_term=candidate.target_term)
        if not support['supported']:
            if not support.get('search_eligible',False):
                discarded+=1; continue
            target=canonical(candidate.target_term)
            anchor=next((n for n in support['matched_ingredients'] if n!=target),None)
            if not anchor:
                discarded+=1; continue
            if obj.stage!='verify' and cached_support is None:
                pending.append(candidate.model_dump()); continue
            external=cached_support if cached_support is not None else searcher.verify_combination(support['dish_family'],target,anchor,inspector)
            if not external['supported']:
                discarded+=1; continue
            support={**external,'db_other_recipe_count':support['other_recipe_count'],
                'ingredient_parsing_complete':support.get('ingredient_parsing_complete',False)}
        matches=[]
        if hasattr(catalog,'food_matches'):
            for term in terms:
                matches=catalog.food_matches(db,term)
                if matches: break
        matches = [m for m in matches if not conflicts(restrictions,[m['name']])]
        tags = {'culinary_suitability_confirmation_required','portion_confirmation_required',
                'allergen_label_confirmation_required','nutrition_effect_not_verified','evidence_excerpt_limited'}
        if not support.get('ingredient_parsing_complete',True): tags.add('structured_ingredients_pending')
        if support.get('evidence_type')=='external_recipe_excerpts':
            tags.add('recipe_author_independence_not_verified')
        tags.add('food_identity_confirmation_required' if matches else 'nutrition_database_match_pending')
        if any(t!=candidate.target_term for t in terms): tags.add('catalog_translation_confirmation_required')
        if any('pulmuone.co.kr' in s['url'] for s in citations): tags.add('manufacturer_source_confirmation_required')
        for match in matches:
            basis = number(match['basis_amount'])
            match['nutrition_per_100g'] = {n: round(float(v) * 100 / basis, 4)
                if (v := match['nutrients'].get(n)) is not None and number(v) is not None and basis and match['basis_unit']=='g' else None for n in NUTRIENTS}
        results.append({**candidate.model_dump(), 'proposal_code':f'proposal_{len(results)+1}',
            'catalog_matches':matches, 'sources':citations, 'tags':sorted(tags),
            'combination_support':support,
            'requires_confirmation':True, 'can_auto_apply':False})
    from .substitution_preview import issue
    for candidate in results:
        candidate['preview_token']=issue(cache,obj,context,deepcopy(candidate))
    if obj.stage=='propose' and not analysis_cached:
        try:cache.set(analysis_key,json.dumps({'candidates':public_analysis},ensure_ascii=False).encode(),300)
        except CacheUnavailable:pass
    if pending:
        # Persist validated public terms only, no people, constraints or matches.
        cache.set(proposals_key,json.dumps({'candidates':pending},ensure_ascii=False).encode(),300)
        return {'status':'combination_verification_required','candidates':results,'sources':sources,
            'pending_candidate_count':len(pending),
            'message':'대체 후보의 주요 재료 조합을 외부 레시피에서 확인합니다.'}
    return {'status':'substitution_proposals' if results else 'no_evidence_candidates',
        'candidates':results, 'sources':sources, 'provenance':context['provenance'],
        'evidence_cache':found.get('evidence_cache','not_available'),
        'discarded_unverified_candidates':discarded,
        'message':'검색 근거에서 찾은 대체 제안입니다. 정확한 제품·성분·분량을 확인해야 하며 영양 개선은 아직 확정하지 않습니다.'}
