"""Compact cutover contract with isolated synthetic SQL fixtures only."""
import json
from copy import deepcopy
from uuid import uuid4
import pytest
from app.services.lg_kini_repository import Repository
from app.services.lg_kini_recommendations import recommend
from app.services.lg_kini_api import Conditions
from app.services.private_ids import private_id, uuid_id, recommendation_id
from app.services.recommendation_storage import (CONDITION_KEYS, CANDIDATE_KEYS, conditions_for_runtime,
    conditions_for_storage, candidates_for_storage, hydrate_candidates, changed_for_runtime, changed_for_storage)
from test_lg_kini_contract import db, http, ACCOUNT, PERSON, OTHER, request_conditions, rules


@pytest.fixture
def v2(db, monkeypatch):
    monkeypatch.setenv('KINI_PRIVATE_STORAGE_VERSION','compact_v2')
    db.execute("ALTER TABLE kini_private.recommendations ADD COLUMN warnings TEXT DEFAULT '[]'")
    db.execute("""CREATE TABLE kini_private.operation_logs(
        id TEXT, account_id TEXT, member_id TEXT, category TEXT, event_name TEXT, dedupe_key TEXT,
        status TEXT, details TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP)""")
    counter = iter(range(1,100))
    monkeypatch.setattr('app.services.lg_kini_repository.new_private_id', lambda db,prefix:prefix+str(next(counter)).zfill(6))
    return db


def save(repo, **changes):
    conditions=request_conditions(**changes)
    result=recommend(repo,conditions,ranker=rules)
    return repo.save_recommendation(conditions,result)


def test_candidate_id_batch_uses_original_allocator_once_per_row(monkeypatch):
    monkeypatch.setenv('KINI_PRIVATE_CANONICAL_IDS', 'short_v1')
    calls = []
    class Database:
        is_postgres = True
        def execute(self, query, params):
            calls.append(params)
            assert "kini_private.next_resource_id('CA')" in query
            assert 'generate_series(1, ?)' in query
            return [{'id':f'CA{n:06d}'} for n in range(1, params[0]+1)]
    repo = Repository(Database(), ACCOUNT)
    assert repo._candidate_ids([]) == []
    assert repo._candidate_ids([{}] * 34) == [f'CA{n:06d}' for n in range(1, 35)]
    assert calls == [(34,)]


def test_compact_save_reads_only_names_when_resolving_requested_ingredients(v2):
    repo = Repository(v2, ACCOUNT)
    queries = []
    result = recommend(repo, request_conditions(), ranker=rules)
    v2.connection.set_trace_callback(queries.append)
    try:
        repo.save_recommendation(request_conditions(), result)
        assert not any('FROM public.ingredients' in q for q in queries)
        repo.save_recommendation(request_conditions(required_ingredients=['콩']), result)
        assert [q for q in queries if 'FROM public.ingredients' in q] == [
            'SELECT id,name FROM public.ingredients ORDER BY id']
    finally:
        v2.connection.set_trace_callback(None)


def test_compact_write_read_and_rc_http_restore(v2, http):
    repo=Repository(v2,ACCOUNT)
    saved=save(repo)
    assert saved['request_id']=='RC000001'
    row=v2.execute('SELECT * FROM kini_private.recommendations').fetchone()
    assert set(json.loads(row['conditions']))==set(CONDITION_KEYS)
    assert '_outcome' not in row['conditions']
    assert 'household_id' not in row['conditions'] and 'participant_ids' not in row['conditions']
    assert set(json.loads(row['candidates'])[0])==CANDIDATE_KEYS
    loaded=repo.recommendation(saved['request_id'])
    assert loaded['conditions']['household_id']==ACCOUNT
    assert loaded['conditions']['participant_ids']==[PERSON]
    assert loaded['conditions']['_outcome']['status']=='recommendations_available'
    assert loaded['candidates'][0]['stock_status']==saved['recommendations'][0]['stock_status']
    assert loaded['candidates'][0]['nutrition_per_serving']==saved['recommendations'][0]['nutrition_per_serving']
    client,headers=http
    response=client.get('/api/recommendations/'+saved['request_id'],headers=headers)
    assert response.status_code==200
    assert response.json['status']=='recommendations_available'
    with pytest.raises(PermissionError):Repository(v2,OTHER).recommendation(saved['request_id'])
    details=json.loads(v2.execute('SELECT details FROM kini_private.operation_logs').fetchone()[0])
    assert details['recommendation_id']==saved['request_id']
    assert 'profile_snapshot' not in details


def test_preparation_reads_selected_recipe_and_stock_once(v2, monkeypatch):
    repo = Repository(v2, ACCOUNT)
    saved = save(repo)
    rid = saved['request_id']
    selected = saved['recommendations'][0]['recipe_id']
    calls = []
    def trace(name, method):
        def record(**kwargs):
            calls.append((name, kwargs.get('ids')))
            return method(**kwargs)
        return record
    for name in ('recipes', 'inventory', 'ingredients'):
        monkeypatch.setattr(repo, name, trace(name, getattr(repo, name)))
    restored, recipe, ingredients, stock = repo.preparation_inputs(rid, selected)
    assert recipe['id'] == selected and ingredients
    assert '_outcome' not in restored['conditions']
    assert [c['recipe_id'] for c in restored['candidates']] == [selected]
    assert calls == [('recipes', [selected]), ('ingredients', None), ('inventory', None)]
    with pytest.raises(PermissionError):
        Repository(v2, OTHER).preparation_inputs(rid, selected)
    with pytest.raises(ValueError):
        repo.preparation_inputs(rid, 'recipe:unrelated')
    assert len(calls) == 3


def test_empty_safe_result_is_not_a_failure(v2):
    repo=Repository(v2,ACCOUNT)
    saved=save(repo,cuisine='japanese')
    row=v2.execute('SELECT status,warnings,conditions FROM kini_private.recommendations').fetchone()
    assert row['status']=='no_safe_recommendation'
    restored=repo.recommendation(saved['request_id'])
    assert restored['conditions']['_outcome']['status']=='no_safe_recommendation'
    assert restored['conditions']['_outcome']['warnings']==json.loads(row['warnings'])


def test_compact_custom_overrides_survive_catalog_hydration(v2):
    repo=Repository(v2,ACCOUNT);conditions=request_conditions()
    result=recommend(repo,conditions,ranker=rules)
    candidate=result['recommendations'][0]
    candidate['adjustments']=[{'kind':'confirmed_change'}]
    candidate['ingredients']=[{'ingredient_id':'ingredient:bean','name':'콩','quantity_g':123}]
    candidate['nutrition_per_serving']['energy_kcal']=123
    candidate['steps']=['사용자가 확인한 조리 단계']
    candidate['servings']=3
    snapshot=deepcopy(candidate)
    saved=repo.save_recommendation(conditions,result)
    loaded=repo.recommendation(saved['request_id'])['candidates'][0]
    for key in ('ingredients','nutrition_per_serving','servings','steps'):
        assert loaded[key]==snapshot[key]


def test_null_safety_is_never_implicitly_authorized(v2):
    repo=Repository(v2,ACCOUNT);saved=save(repo)
    row=v2.execute('SELECT candidates FROM kini_private.recommendations').fetchone()
    stored=json.loads(row[0]);stored[0]['review']['can_start']=None
    v2.execute('UPDATE kini_private.recommendations SET candidates=?',(json.dumps(stored),))
    loaded=repo.recommendation(saved['request_id'])
    assert loaded['candidates'][0]['can_start_cooking'] is False
    assert loaded['conditions']['_outcome']['status']=='no_safe_recommendation'


@pytest.mark.parametrize('reference',[0,True,-1,999,'1'])
def test_invalid_warning_refs_fail_closed(v2, reference):
    repo=Repository(v2,ACCOUNT);saved=save(repo)
    row=v2.execute('SELECT candidates FROM kini_private.recommendations').fetchone()
    stored=json.loads(row[0]);stored[0]['review']['warning_refs']=[reference]
    v2.execute('UPDATE kini_private.recommendations SET candidates=?',(json.dumps(stored),))
    with pytest.raises(ValueError):repo.recommendation(saved['request_id'])


def test_eight_conditions_keep_scope_and_priority_separate(v2):
    flat=request_conditions(cuisine='chinese',required_ingredients=['콩'],featured_ingredients=['콩'],
        excluded_ingredients=['땅콩'], ingredient_preferences=[{'ingredient_id':None,'name':'브로콜리','role':'optional',
            'priority':{'reason':'user_priority','use_within_days':2}}])
    stored=conditions_for_storage(flat,Repository(v2,ACCOUNT).ingredients())
    assert stored['ingredient_rules'][1]['ingredient_id']=='ingredient:bean'
    restored=Conditions.model_validate(conditions_for_runtime(stored,ACCOUNT,[PERSON])).model_dump(mode='json')
    assert restored==flat
    forged={**stored,'household_id':OTHER,'participant_ids':['other-person']}
    scoped=conditions_for_runtime(forged,ACCOUNT,[PERSON])
    assert scoped['household_id']==ACCOUNT and scoped['participant_ids']==[PERSON]
    assert changed_for_storage(['cuisine','desired_menu','required_ingredients'])==['menu','ingredient_rules']
    assert changed_for_runtime(flat,{**flat,'cuisine':'japanese'})==['cuisine']


def test_resource_namespaces_remain_distinct():
    assert private_id('RC000001')=='RC000001' and private_id('EM000001')=='EM000001'
    assert recommendation_id('RC000001')=='RC000001'
    for value in ('RC000001','EM000001','H000001'):
        with pytest.raises(ValueError):uuid_id(value)
    with pytest.raises(ValueError):recommendation_id('EM000001')
    assert uuid_id(str(uuid4()))


def test_refine_reads_scoped_conditions_and_only_hydrates_for_different(v2, http, monkeypatch):
    client, headers = http
    source = save(Repository(v2, ACCOUNT))
    path = '/api/recommendations/refine'
    original = Repository.recommendation
    reads = []
    def tracked(repo, rid):
        reads.append(rid)
        return original(repo, rid)
    monkeypatch.setattr(Repository, 'recommendation', tracked)
    def refine(text, rid=source['request_id']):
        return client.post(path, headers=headers, json={'request_id':rid, 'text':text})
    assert refine('20분으로 해줘', 'RC999999').status_code == 403
    quick = refine('20분으로 해줘')
    assert quick.status_code == 200 and quick.json['source_request_id'] == source['request_id']
    assert quick.json['conditions']['cook_time_limit_minutes'] == 20 and reads == []
    different = refine('다른 메뉴 추천해줘')
    assert different.status_code == 200 and reads == [source['request_id']]
    assert different.json['conditions']['excluded_catalog_recipe_ids'] == [
        item['catalog_recipe_id'] for item in source['recommendations']]


def test_condition_index_only_loads_id_name_and_keeps_ambiguous_matches(v2, monkeypatch):
    repo = Repository(v2, ACCOUNT)
    queries = []
    def names(sql):
        queries.append(sql)
        return [{'id':'a','name':'콩'}, {'id':'b','name':'콩 (건조)'}, {'id':'c','name':'양파'}]
    monkeypatch.setattr(v2, 'execute', names)
    base = request_conditions()
    assert repo.condition_ingredient_names(base) is None and not queries
    after = request_conditions(excluded_ingredients=['콩'], required_ingredients=['양파'])
    rules = conditions_for_storage(after, repo.condition_ingredient_names(base, after))['ingredient_rules']
    assert {r['name']: r['ingredient_id'] for r in rules} == {'콩':None, '양파':'c'}
    assert queries == ['SELECT id,name FROM public.ingredients ORDER BY id']



def test_conversation_v2_proposal_confirm_and_replay_keep_eight_key_storage(v2, monkeypatch):
    from app.services.recommendation_conversations import Conversations, NOTICE
    monkeypatch.setenv('KINI_RECOMMENDATION_DIALOGUE_PROVIDER','local')
    original_execute=v2.execute
    def compatible(sql, params=()):
        sql=sql.replace("CURRENT_TIMESTAMP+interval '720 hours'", "'2099-01-01 00:00:00'")
        sql=sql.replace('clock_timestamp()', 'CURRENT_TIMESTAMP')
        return original_execute(sql,params)
    monkeypatch.setattr(v2,'execute',compatible)
    v2.execute("""CREATE TABLE kini_private.conversation_sessions(
        id TEXT PRIMARY KEY,account_id TEXT,source_recommendation_id TEXT,storage_notice_version TEXT,
        status TEXT DEFAULT 'active',current_revision INTEGER DEFAULT 0,
        started_at TEXT DEFAULT CURRENT_TIMESTAMP,last_activity_at TEXT,ended_at TEXT)""")
    v2.execute("""CREATE TABLE kini_private.conversation_turns(
        id TEXT,account_id TEXT,session_id TEXT,base_revision INTEGER,revision INTEGER,
        action TEXT,parser_type TEXT,parser_version TEXT,extracted_changes TEXT,changed_fields TEXT,
        conditions_before TEXT,conditions_after TEXT,interpretation_status TEXT,decision_status TEXT,
        reason_code TEXT,confirmed_turn_id TEXT,execution_status TEXT,payload_hash TEXT,
        result_recommendation_id TEXT,created_at TEXT DEFAULT CURRENT_TIMESTAMP,
        expires_at TEXT DEFAULT '2099-01-01 00:00:00')""")
    v2.execute("""CREATE TABLE kini_private.conversation_messages(
        account_id TEXT,session_id TEXT,turn_id TEXT,sequence_no INTEGER,role TEXT,input_mode TEXT,
        content TEXT,expires_at TEXT,created_at TEXT DEFAULT CURRENT_TIMESTAMP)""")
    repo=Repository(v2,ACCOUNT);initial=save(repo);executions=[]
    def unexpected_hydration(_):
        pytest.fail('Conversation condition reads must not hydrate prior candidates')
    monkeypatch.setattr(repo, 'recommendation', unexpected_hydration)
    def run(conditions,key):
        executions.append(key)
        return repo.save_recommendation(conditions,recommend(repo,conditions,ranker=rules),request_key=key)
    service=Conversations(repo,Conditions,execute=run)
    sid=str(uuid4());proposal_id=str(uuid4());confirm_id=str(uuid4())
    service.start({'session_id':sid,'request_id':initial['request_id'],'storage_notice_version':NOTICE})
    with monkeypatch.context() as checks:
        checks.setattr(repo, 'ingredients', lambda **kw: pytest.fail('no full ingredient lookup on proposal'))
        proposal=service.apply(sid,{'turn_id':proposal_id,'base_revision':0,'action':'refine',
            'text':'일식으로 바꿔줘','input_mode':'text'})
    assert proposal['conditions']['cuisine']=='japanese'
    assert proposal['changed_fields']==['cuisine']
    assert executions==[]
    row=v2.execute('SELECT * FROM kini_private.conversation_turns WHERE id=?',(proposal_id,)).fetchone()
    for key in ('conditions_before','conditions_after'):
        assert set(json.loads(row[key]))==set(CONDITION_KEYS)
    assert json.loads(row['changed_fields'])==['menu']
    assert json.loads(row['extracted_changes'])=={'menu':{'name':None,'cuisine':'japanese'}}
    body={'turn_id':confirm_id,'base_revision':1,'action':'confirm','text':'이 조건으로 다시 추천해줘',
          'input_mode':'text','confirmed_turn_id':proposal_id}
    confirmed=service.apply(sid,body)
    assert confirmed['result_request_id']=='RC000002'
    assert confirmed['execution_status']=='succeeded'
    assert confirmed['recommendation']['request_id'] == 'RC000002'
    assert confirmed['recommendation']['participant_ids'] == [PERSON]
    assert not ({'profile_snapshot', 'weekly_memory'} & confirmed['recommendation'].keys())
    replay = service.apply(sid,body)
    assert replay['result_request_id']=='RC000002' and 'recommendation' not in replay
    assert executions==[confirm_id]



@pytest.mark.parametrize('status,error', [('privacy_blocked',None),('stale_unvalidated',None),('api_error','provider_timeout')])
def test_execution_metadata_keeps_failure_reason_outside_conditions(v2,status,error):
    repo=Repository(v2,ACCOUNT)
    result={'status':status,'recommendations':[],'warnings':['사용자 안내'], 'ranking_source':'local_filter'}
    if error:result['ai_error_code']=error
    saved=repo.save_recommendation(request_conditions(),result)
    restored=repo.recommendation(saved['request_id'])
    expected='api_error' if error else status
    assert restored['conditions']['_outcome']['status']==expected
    assert restored['conditions']['_outcome']['warnings']==['사용자 안내']
    if error:assert restored['conditions']['_outcome']['ai_error_code']==error
    row=v2.execute('SELECT conditions FROM kini_private.recommendations').fetchone()
    assert '_outcome' not in row[0]



def test_missing_current_recipe_stays_blocked_without_fallback(v2,http):
    repo=Repository(v2,ACCOUNT);saved=save(repo)
    v2.execute('DELETE FROM public.recipes')
    row=repo.recommendation(saved['request_id'])
    assert row['candidates'][0]['can_start_cooking'] is False
    assert row['candidates'][0]['nutrition_per_serving']=={}
    assert row['candidates'][0]['recipe_ref']=={'id':'recipe:beans'}
    client,headers=http
    response=client.get('/api/recommendations/'+saved['request_id'],headers=headers)
    assert response.json['status']=='stale_unvalidated'
    assert response.json['recommendations']==[]


def test_malformed_compact_shape_is_not_treated_as_legacy(v2):
    repo=Repository(v2,ACCOUNT);saved=save(repo)
    row=v2.execute('SELECT candidates FROM kini_private.recommendations').fetchone()
    candidates=json.loads(row[0]);candidates[0]['unexpected']='ignored would be unsafe'
    v2.execute('UPDATE kini_private.recommendations SET candidates=?',(json.dumps(candidates),))
    with pytest.raises(ValueError):repo.recommendation(saved['request_id'])
