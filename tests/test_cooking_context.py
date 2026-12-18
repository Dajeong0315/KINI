"""Synthetic memory/semantic contract checks. Never call an actual model or DB."""
from copy import deepcopy
import json
from types import SimpleNamespace

import pytest
from pydantic import ValidationError
import requests

from app.services.cooking_dialogue import DialogueRequest, advance
from app.services.cooking_context import CookingContext
from app.services import cooking_context_ai as ai
from test_lg_kini_contract import db, http


@pytest.fixture
def context():
    return {'session_id':17,'version':'a'*64,'ingredients':[
        {'ingredient_id':1,'name':'소금','aliases':['소금']},
        {'ingredient_id':2,'name':'설탕','aliases':['설탕']},
        {'ingredient_id':3,'name':'땅콩','aliases':['땅콩']},
        {'ingredient_id':4,'name':'달걀','aliases':['달걀']}],
        'blocked_ids':[3],'participants':[{'id':9,'name':'민수','profile':{'private_marker':'not_for_model'}}],
        'steps':[],'source':{},'recipe_changed':False}


def turn(ctx, previous=None, text='', action='utterance', interpret=None):
    return advance(ctx,DialogueRequest(request_id='context-test',purpose='change_tracking',
        action=action if previous else 'start',text=text if previous and action=='utterance' else '',
        state=previous['state'] if previous else None),interpret_capture=interpret)


@pytest.mark.parametrize('reply', ['60g', '60그램이야', '육십 그램이요', '60g 넣었어', '60g을 추가했어요.'])
def test_cooking_quantity_reply_fills_the_last_missing_add_once(context, reply):
    context['ingredients'].append({'ingredient_id':5, 'name':'삼겹살'})
    r = turn(context, turn(context), '삼겹살 60 추가해줘')
    change, = r['state']['capture']['changes']
    assert change['quantity'] is None and change['unit'] is None
    assert '단위' in r['answer']
    r = turn(context, r, reply, interpret=lambda *_: pytest.fail('No model needed for an amount'))
    change, = r['state']['capture']['changes']
    assert (change['ingredient_id'], change['operation'], change['quantity'], change['unit']) == (5, 'add', 60, 'g')
    assert '삼겹살' in r['answer'] and '60g' in r['answer']
    assert not r['state']['capture']['unresolved_ingredient']
    assert turn(context, r, '80g')['state']['capture'] == r['state']['capture']


@pytest.mark.parametrize('other', ['설탕 더 넣었어', '없는재료 넣었어', '설탕은 언제 넣어?', '소금 빼줘'])
def test_bare_quantity_does_not_guess_across_topics_or_unresolved_changes(context, other):
    r = turn(context, turn(context), '소금 더 넣었어')
    r = turn(context, r, other)
    assert turn(context, r, '60g')['state']['capture'] == r['state']['capture']


def test_cooking_quantity_needs_unit_and_preserves_member_and_planned_use(context):
    r = turn(context, turn(context), '민수 것에는 소금 추가할게')
    r = turn(context, r, '3')
    assert '단위' in r['answer'] and r['state']['capture']['changes'][0]['quantity'] is None
    assert turn(context, r, '3g 넣어도 돼?')['state']['capture'] == r['state']['capture']
    change, = turn(context, r, '3g')['state']['capture']['changes']
    assert change['member_id'] == 9 and change['planned'] and change['quantity'] == 3


def test_bare_quantity_answers_one_question_at_a_time_and_does_not_overwrite_later(context):
    r=turn(context)
    r=turn(context,r,'소금 더 넣었어')
    r=turn(context,r,'설탕 더 넣었어')
    r=turn(context,r,action='complete')
    assert r['state']['conversation_context']['pending_question']['ingredient_id']==1
    r=turn(context,r,'2g')
    assert r['state']['capture']['changes'][0]['quantity']==2
    assert r['state']['capture']['changes'][0]['operation']=='add'
    assert r['state']['conversation_context']['pending_question']['ingredient_id']==2
    assert '설탕' in r['answer']
    r=turn(context,r,'3g')
    assert r['state']['capture']['changes'][1]['quantity']==3
    assert r['state']['conversation_context']['pending_question'] is None
    before=deepcopy(r['state']['capture'])
    assert turn(context,r,'4g')['state']['capture']==before


def test_question_does_not_consume_pending_and_unknown_amount_advances_queue(context):
    r=turn(context,turn(context),'소금 더 넣었어')
    r=turn(context,r,action='complete')
    r=turn(context,r,'설탕 넣어도 돼?')
    assert r['state']['conversation_context']['pending_question']['ingredient_id']==1
    r=turn(context,r,'모르겠어')
    assert r['state']['capture']['changes'][0]['quantity'] is None
    assert r['state']['conversation_context']['pending_question'] is None
    r=turn(context,r,action='complete')
    assert '얼마나 사용했어' not in r['answer']


def test_followup_family_target_and_review_amount(context):
    r=turn(context,turn(context),'아이 것에는 소금 더 넣었어')
    r=turn(context,r,action='complete')
    assert r['state']['conversation_context']['pending_question']['kind']=='member'
    r=turn(context,r,'민수')
    assert r['state']['capture']['changes'][0]['member_id']==9
    assert r['state']['conversation_context']['pending_question']['kind']=='quantity'
    r=turn(context,r,'한 작은술')
    c=r['state']['capture']['changes'][0]
    assert c['quantity']==1 and c['unit']=='작은술' and c['member_id']==9


def test_replacement_source_answer_is_not_a_second_use(context):
    context['base_ingredients']=[context['ingredients'][0]]
    r=turn(context,turn(context),'설탕으로 바꿔 넣을게')
    r=turn(context,r,action='complete')
    assert r['state']['conversation_context']['pending_question']['kind']=='replacement_source'
    r=turn(context,r,'소금')
    c=r['state']['capture']['changes'][0]
    assert c['ingredient_id']==2 and c['replacement_source_id']==1 and not c['replacement_source_unknown']
    assert len(r['state']['capture']['changes'])==1
    r=turn(context,r,'2g')
    assert r['state']['capture']['changes'][0]['quantity']==2
    assert any('소금 대신' in row for row in r['review_rows'])


def test_pending_answer_does_not_clear_a_separate_unresolved_utterance(context):
    r=turn(context,turn(context),'소금 더 넣었어')
    r=turn(context,r,action='complete')
    r=turn(context,r,'없는재료 넣었어')
    assert r['state']['capture']['unresolved_ingredient']
    r=turn(context,r,'3g')
    assert r['state']['capture']['unresolved_ingredient']
    assert turn(context,r,'맞아 저장해')['effect']=='none'


def test_local_pronoun_correction_and_cancel_keep_operation(context):
    r=turn(context,turn(context),'소금 2g 더 넣었어')
    r=turn(context,r,'그거 3g으로 고쳐줘')
    c=r['state']['capture']['changes'][0]
    assert c['quantity']==3 and c['operation']=='add'
    r=turn(context,r,'그건 취소해')
    assert r['state']['capture']['changes']==[]


def test_bare_number_or_vague_quantity_asks_unit_without_inventing_grams(context):
    r=turn(context,turn(context),'소금 더 넣었어')
    r=turn(context,r,action='complete')
    for reply in ['3','조금']:
        checked=turn(context,r,reply)
        assert '숫자와 단위' in checked['answer'] and checked['effect']=='none'
        assert checked['state']['capture']['changes'][0]['quantity'] is None
        assert checked['state']['conversation_context']['pending_question']['ingredient_id']==1


def test_manual_quantity_edit_invalidates_pending_pointer_on_server(context):
    r=turn(context,turn(context),'소금 더 넣었어')
    r=turn(context,r,action='complete')
    r['state']['capture']['changes'][0].update(quantity=7,unit='g')
    checked=turn(context,r,'3g')
    assert checked['state']['capture']['changes'][0]['quantity']==7
    assert checked['state']['conversation_context']['pending_question'] is None


def test_reviewed_egg_alias_does_not_merge_two_catalog_ids(context):
    r=turn(context,turn(context),'계란 두 알 넣었어')
    assert r['state']['capture']['changes'][0]['ingredient_id']==4
    duplicate=deepcopy(context)
    duplicate['ingredients'].append({'ingredient_id':5,'name':'계란','aliases':['계란']})
    r=turn(duplicate,turn(duplicate),'계란 두 알 넣었어')
    assert r['state']['capture']['changes'][0]['ingredient_id']==5


@pytest.mark.parametrize('spoken,expected', [
    ('소세지','소시지'), ('쏘세지','소시지'), ('비엔나 소세지','비엔나소시지'),
    ('닭가슴살소세지','닭가슴살소시지'), ('닭가슴살 소세지','닭가슴살소시지'),
    ('후랑크 소세지','프랑크소시지'), ('프랑크소세지','프랑크소시지'),
    ('올리브 오일','올리브유'), ('감자전분가루','감자전분'), ('케찹','케첩'),
    ('돈까스 소스','돈가스소스'), ('마요네스','마요네즈'), ('브로컬리','브로콜리'),
])
def test_reviewed_food_spellings_prefer_the_whole_product(context, spoken, expected):
    names = {'소시지','닭가슴살','비엔나소시지','프랑크소시지','닭가슴살소시지','돈가스','소스',expected}
    context['ingredients'] += [{'ingredient_id':'food:'+s, 'name':s} for s in names]
    context['public_spellings'] = lambda name: pytest.fail('known alias must stay local')
    result = turn(context,turn(context),spoken+' 50g 넣을게')
    change, = result['state']['capture']['changes']
    assert change['ingredient_id'] == 'food:'+expected
    assert (change['quantity'],change['unit'],change['planned']) == (50,'g',True)
    assert expected in result['answer']


def test_spelling_collision_compounds_and_allergies(context):
    context['ingredients'].append({'ingredient_id':5,'name':'소시지'})
    context['blocked_ids'].append(5)
    assert turn(context,turn(context),'소세지 50g 추가해줘')['reason_code']=='safety_confirmation_required'
    assert not turn(context,turn(context),'소세지빵 50g 추가해줘')['state']['capture']['changes']
    context['ingredients'].append({'ingredient_id':6,'name':'소세지'})
    assert turn(context,turn(context),'소세지 50g 추가해줘')['state']['capture']['changes'][0]['ingredient_id']==6


def test_public_spelling_lookup_is_local_match_only_and_rechecks_safety(context,monkeypatch):
    from app.services.ai.runtime_inspector import OllamaPrivacyInspector
    from app.services.ai.langchain_ranker import LangChainRanker
    for key,value in [('KINI_B_AI_MODE','real'),('KINI_B_EXTERNAL_APPROVED','1'),
                      ('KINI_RECOMMENDATION_DIALOGUE_PROVIDER','openai'),('OLLAMA_MODEL','fixture')]:
        monkeypatch.setenv(key,value)
    checked, sent = [], []
    def invoke(self, payload, output_model, instructions, **options):
        sent.append(payload)
        assert options['timeout_seconds'] <= 4
        return {'spellings':['파프리커']}, {}
    monkeypatch.setattr(LangChainRanker,'_invoke',invoke)
    monkeypatch.setattr(OllamaPrivacyInspector,'inspect',lambda self,data: checked.append(data) or True)
    context['ingredients'].extend([{'ingredient_id':5,'name':'파프리카'}, {'ingredient_id':6,'name':'파'}])
    context['public_spellings'] = ai.public_spellings
    start = turn(context)
    for phrase in ['파프리커 50g 넣어도 돼?', '파프리커 50g 넣지 마', '민수 파프리커 50g 추가해줘']:
        assert not turn(context,start,phrase)['state']['capture']['changes']
    assert not sent
    phrase = '파프리커 50g 추가했어'
    change, = turn(context,start,phrase)['state']['capture']['changes']
    assert (change['ingredient_id'],change['operation'],change['quantity']) == (5,'add',50)
    assert checked == sent == [{'ingredient':'파프리카'}]
    assert 'aliases' not in context['ingredients'][-2]
    context['blocked_ids'].append(5)
    assert turn(context,start,phrase)['reason_code']=='safety_confirmation_required'
    context['blocked_ids'].remove(5)
    monkeypatch.setattr(OllamaPrivacyInspector,'inspect',lambda self,data:False)
    assert not turn(context,start,phrase)['state']['capture']['changes']
    assert len(sent)==2
    monkeypatch.setattr(OllamaPrivacyInspector,'inspect',lambda self,data:True)
    def timeout(*args,**kwargs):
        raise TimeoutError()
    monkeypatch.setattr(LangChainRanker,'_invoke',timeout)
    assert turn(context,start,phrase)['reason_code']=='ingredient_required'
    monkeypatch.setenv('KINI_B_AI_MODE','rules-only')
    monkeypatch.setattr(LangChainRanker,'_invoke',lambda *a,**kw:pytest.fail('disabled model'))
    assert not turn(context,start,phrase)['state']['capture']['changes']
    context['ingredients'].append({'ingredient_id':7,'name':'파프리코'})
    context['public_spellings']=lambda name:pytest.fail('ambiguous name')
    ambiguous=turn(context,start,phrase)
    assert not ambiguous['state']['capture']['changes']
    assert '파프리카' in ambiguous['answer'] and '파프리코' in ambiguous['answer']


def test_memory_is_bounded_and_cleared_on_confirmation_and_end(context):
    r=turn(context)
    for n in range(8):r=turn(context,r,f'소금 {n+1}g 넣었어')
    assert len(r['state']['conversation_context']['recent_turns'])==6
    ended=turn(context,r,action='end')
    assert ended['state']['conversation_context'] is None
    r=turn(context,r,action='complete')
    r=turn(context,r,'맞아 저장해')
    assert r['effect']=='save_cooking_review' and r['state']['conversation_context'] is None
    assert 'recent_turns' not in json.dumps(r['state']['capture'])


def test_untrusted_memory_rejects_unknown_family_and_extra_fields(context):
    r=turn(context)
    r['state']['conversation_context']['last_target']={'ingredient_id':1,'member_id':999}
    with pytest.raises(ValueError,match='Unknown dialogue memory'):turn(context,r,'그거 3g으로 고쳐줘')
    with pytest.raises(ValidationError):CookingContext.model_validate({'confirmed':True})
    with pytest.raises(ValidationError):CookingContext.model_validate({'recent_turns':[{'role':'user','text':'x'}]*7})


def mock_model(monkeypatch, decision):
    monkeypatch.setenv('KINI_COOKING_LOCAL_AI','1')
    monkeypatch.setenv('OLLAMA_BASE_URL','http://127.0.0.1:11434')
    calls=[]
    def post(url,**kwargs):
        calls.append(kwargs)
        assert url=='http://127.0.0.1:11434/api/chat'
        assert kwargs['timeout']==(1,6) and not kwargs['allow_redirects']
        assert kwargs['proxies']=={'http':'','https':'','all':''}
        assert 'not_for_model' not in json.dumps(kwargs['json'])
        return SimpleNamespace(status_code=200,json=lambda:{'done':True,'message':{'content':json.dumps(decision)}})
    monkeypatch.setattr(ai.requests,'post',post)
    return calls


# These model-only probes use a formulation outside the bounded local shortcut.
# The original explicit forms have separate no-model regression checks below.
def test_compound_semantic_changes_are_grounded_and_atomic(context,monkeypatch):
    calls=mock_model(monkeypatch,{'intent':'record','changes':[
        {'ingredient_ref':'i0','operation':'set','quantity_text':'2g'},
        {'ingredient_ref':'i1','operation':'set','quantity_text':'3g'}]})
    r=turn(context,turn(context),'방금 소금 2g 넣고 설탕 3g 넣었어',interpret=ai.understand_capture)
    assert len(calls)==1
    assert [(c['ingredient_id'],c['quantity']) for c in r['state']['capture']['changes']]==[(1,2),(2,3)]
    assert '소금 2g' in r['answer'] and '설탕 3g' in r['answer']


def test_llm_can_connect_pronoun_to_last_target_and_explicit_family(context,monkeypatch):
    calls=mock_model(monkeypatch,{'intent':'correct','changes':[
        {'ingredient_ref':'i0','member_ref':'p0','operation':'set','quantity_text':'3g'}]})
    r=turn(context,turn(context),'민수 것에 소금 2g 넣었어')
    r=turn(context,r,'방금 그거 민수 것은 3g으로 수정해줘',interpret=ai.understand_capture)
    assert len(calls)==1
    assert r['state']['capture']['changes'][0]['quantity']==3
    payload=json.loads(calls[0]['json']['messages'][1]['content'])
    assert payload['last_target']['ingredient_ref']=='i0' and payload['recent_turns']


def test_semantic_correction_replaces_old_record_instead_of_adding_twice(context,monkeypatch):
    mock_model(monkeypatch,{'intent':'correct','changes':[
        {'ingredient_ref':'i1','correction_source_ref':'i0','operation':'add','quantity_text':'3g'}]})
    r=turn(context,turn(context),'소금 2g 더 넣었어')
    r=turn(context,r,'방금 소금 2g이라고 했는데 설탕 3g 추가한 거야',interpret=ai.understand_capture)
    changes=r['state']['capture']['changes']
    assert len(changes)==1 and changes[0]['ingredient_id']==2 and changes[0]['quantity']==3


def test_local_retarget_moves_common_change_to_named_person(context,monkeypatch):
    mock_model(monkeypatch,{'intent':'correct','changes':[
        {'ingredient_ref':'i0','member_ref':'p0','operation':'add'}]})
    r=turn(context,turn(context),'소금 2g 더 넣었어')
    r=turn(context,r,'아까 그거 민수 것에만 넣은 거야',interpret=ai.understand_capture)
    changes=r['state']['capture']['changes']
    assert len(changes)==1 and changes[0]['member_id']==9 and changes[0]['quantity']==2


def test_unmapped_family_role_is_never_guessed(context,monkeypatch):
    mock_model(monkeypatch,{'intent':'correct','changes':[
        {'ingredient_ref':'i0','member_ref':'p0','operation':'set','quantity_text':'3g'}]})
    r=turn(context,turn(context),'소금 2g 넣었어')
    r=turn(context,r,'그거 엄마 것은 3g으로 수정해줘',interpret=ai.understand_capture)
    assert r['effect']=='none' and r['state']['capture']['changes'][0]['member_id'] is None


@pytest.mark.parametrize('decision',[
    {'intent':'execute_sql','changes':[]},
    {'intent':'record','confirmed':True,'changes':[]},
    {'intent':'record','changes':[{'ingredient_ref':'i99','operation':'set','quantity_text':'2g'}]},
    {'intent':'record','changes':[{'ingredient_ref':'i0','operation':'set','quantity_text':'999g'}]},
    {'intent':'record','changes':[{'ingredient_ref':'i0','operation':'set','quantity_text':'3g'}]},
    {'intent':'record','changes':[{'ingredient_ref':'i0','member_ref':'p0','operation':'set','quantity_text':'2g'}]},
    {'intent':'record','changes':[{'ingredient_ref':'i0','operation':'exclude'}]},
    {'intent':'record','changes':[],'needs_clarification':True},
])
def test_bad_or_ungrounded_model_result_never_mutates_draft(context,monkeypatch,decision):
    mock_model(monkeypatch,decision)
    start=turn(context)
    r=turn(context,start,'방금 소금 2g 넣고 설탕 3g 넣었어',interpret=ai.understand_capture)
    assert r['state']['capture']['changes']==[] and r['effect']=='none'
    assert r['state']['capture']['unresolved_ingredient']


def test_model_quantity_substring_cannot_change_twelve_grams_to_two(context,monkeypatch):
    mock_model(monkeypatch,{'intent':'record','changes':[
        {'ingredient_ref':'i0','operation':'set','quantity_text':'2g'}]})
    r=turn(context,turn(context),'방금 소금 12g 넣고 설탕 3g 넣었어',interpret=ai.understand_capture)
    assert not r['state']['capture']['changes']


@pytest.mark.parametrize('utterance',['계란 열두 알 넣었어','계란 한 알 반 넣었어'])
def test_unsupported_korean_compound_quantity_is_not_silently_truncated(context,utterance):
    r=turn(context,turn(context),utterance)
    assert r['state']['capture']['changes'][0]['quantity'] is None


def test_simple_and_pending_answers_do_not_call_llm(context):
    def forbidden(*args):pytest.fail('Clear literal/pending answer must use rules')
    r=turn(context,turn(context),'소금 더 넣었어',interpret=forbidden)
    r=turn(context,r,action='complete',interpret=forbidden)
    r=turn(context,r,'3g',interpret=forbidden)
    assert r['state']['capture']['changes'][0]['quantity']==3


def test_unsafe_compound_warns_before_model(context):
    def forbidden(*args):pytest.fail('Safety cannot be delegated to model')
    r=turn(context,turn(context),'소금 2g 넣고 땅콩 3g 넣었어',interpret=forbidden)
    assert r['reason_code']=='safety_confirmation_required' and not r['state']['capture']['changes']


@pytest.mark.parametrize('base',['https://example.com','http://example.com','http://127.0.0.1:11434/path','http://user:pw@127.0.0.1:11434'])
def test_context_model_never_sends_off_loopback(context,monkeypatch,base):
    monkeypatch.setenv('KINI_COOKING_LOCAL_AI','1');monkeypatch.setenv('OLLAMA_BASE_URL',base)
    monkeypatch.setattr(ai.requests,'post',lambda *a,**k:pytest.fail('Off-server call'))
    r=turn(context,turn(context),'방금 소금 2g 넣고 설탕 3g 넣었어',interpret=ai.understand_capture)
    assert not r['state']['capture']['changes']


def test_timeout_has_no_retry_and_keeps_previous_changes(context,monkeypatch):
    monkeypatch.setenv('KINI_COOKING_LOCAL_AI','1');monkeypatch.setenv('OLLAMA_BASE_URL','http://127.0.0.1:11434')
    calls=[]
    def post(*a,**k):calls.append(1);raise requests.Timeout()
    monkeypatch.setattr(ai.requests,'post',post)
    r=turn(context,turn(context),'소금 2g 넣었어')
    original=deepcopy(r['state']['capture']['changes'])
    r=turn(context,r,'그거 민수 것에만 사용했어',interpret=ai.understand_capture)
    assert r['state']['capture']['changes']==original and calls==[1]


def test_model_cannot_apply_only_one_of_multiple_explicit_ingredients(context,monkeypatch):
    mock_model(monkeypatch,{'intent':'record','changes':[
        {'ingredient_ref':'i0','operation':'set','quantity_text':'2g'}]})
    r=turn(context,turn(context),'방금 소금 2g 넣고 설탕 3g 넣었어',interpret=ai.understand_capture)
    assert not r['state']['capture']['changes']
    assert r['reason_code']=='context_required'


def test_model_cannot_replace_prior_extra_amount_with_set(context,monkeypatch):
    mock_model(monkeypatch,{'intent':'record','changes':[
        {'ingredient_ref':'i0','operation':'set','quantity_text':'3g'}]})
    r=turn(context,turn(context),'소금 2g 더 넣었어')
    before=deepcopy(r['state']['capture']['changes'])
    r=turn(context,r,'아까 그거 3g 더 넣었어',interpret=ai.understand_capture)
    assert r['state']['capture']['changes']==before
    assert r['reason_code']=='context_required'


def test_context_model_has_bounded_generation_and_input(context,monkeypatch):
    calls=mock_model(monkeypatch,{'intent':'unknown','changes':[],'needs_clarification':True})
    r=turn(context,turn(context),'방금 소금 2g 넣고 설탕 3g 넣었어',interpret=ai.understand_capture)
    assert calls[0]['json']['options']=={'temperature':0,'num_ctx':4096,'num_predict':220}
    state=DialogueRequest(request_id='bounded',purpose='change_tracking',action='utterance',text='소금',state=r['state']).state
    count=len(calls)
    assert ai.understand_capture('소금 '+('긴 문맥 '*1500),context,state) is None
    assert len(calls)==count


def test_http_pending_roundtrip_and_confirmed_snapshot_exclude_raw_context(http,db,monkeypatch):
    from uuid import uuid4
    from test_cooking_interview import seed_cooking
    from app.services import lg_kini_cooking_review
    client,headers=http;cooking=seed_cooking(db,client,headers)
    path=f"/api/cooking-sessions/{cooking['id']}"
    def post(body):
        response=client.post(path+'/dialogue',headers=headers,json={'request_id':str(uuid4()),'purpose':'change_tracking',**body})
        assert response.status_code==200
        return response.json['state']
    state=post({'action':'start'})
    state=post({'action':'utterance','text':'콩 좀 더 넣었어','state':state})
    state=post({'action':'complete','state':state})
    assert state['conversation_context']['pending_question']['kind']=='quantity'
    state=post({'action':'utterance','text':'3g','state':state})
    assert state['capture']['changes'][0]['quantity']==3
    monkeypatch.setattr(lg_kini_cooking_review,'deduct_known_usage',lambda *a:([],[]))
    response=client.post(path+'/review',headers=headers,json={'request_id':str(uuid4()),'confirmed':True,
        'context_version':state['context_version'],'capture':state['capture']})
    assert response.status_code==200
    stored=db.execute('SELECT ingredients FROM kini_private.cooking_sessions WHERE id=?',(cooking['id'],)).fetchone()[0]
    assert 'recent_turns' not in stored and 'pending_question' not in stored and '콩 좀 더 넣었어' not in stored

@pytest.mark.parametrize('text', ['아니, 총 50g이야', '그거 총 50g으로 고쳐줘', '총 오십 그램'])
def test_explicit_total_replaces_additional_amount_without_a_model(context, text):
    def forbidden(*args):
        pytest.fail('Explicit total correction must not need model inference')
    r = turn(context, turn(context), '소금 2g 더 넣었어')
    r = turn(context, r, text, interpret=forbidden)
    change = r['state']['capture']['changes'][0]
    assert (change['operation'], change['quantity'], change['unit']) == ('set', 50, 'g')
    assert r['effect'] == 'draft_updated'


def test_total_correction_keeps_family_target_other_records_and_planned_status(context):
    r = turn(context, turn(context), '설탕 3g 넣었어')
    r = turn(context, r, '민수 것에는 소금 2g 더 넣을게')
    r = turn(context, r, '아니 총 50g이야')
    changes = r['state']['capture']['changes']
    assert changes[0]['ingredient_id'] == 2 and changes[0]['quantity'] == 3
    assert changes[1]['member_id'] == 9 and changes[1]['planned']
    assert changes[1]['operation'] == 'set' and changes[1]['quantity'] == 50


@pytest.mark.parametrize('text', ['총 50g 넣어도 돼?', '총 50g인지 60g인지 모르겠어',
    '총 -50g', '총 50', '총 50g 더 넣었어'])
def test_unclear_total_does_not_replace_prior_amount(context, text):
    r = turn(context, turn(context), '소금 2g 더 넣었어')
    before = deepcopy(r['state']['capture']['changes'])
    r = turn(context, r, text)
    assert r['state']['capture']['changes'] == before


def test_total_cannot_silently_answer_a_different_pending_ingredient(context):
    r = turn(context, turn(context), '소금 더 넣었어')
    r = turn(context, r, '설탕 3g 더 넣었어')
    r = turn(context, r, action='complete')
    before = deepcopy(r['state']['capture']['changes'])
    assert r['state']['conversation_context']['pending_question']['ingredient_id'] == 1
    r = turn(context, r, '아니 총 50g이야')
    assert r['state']['capture']['changes'] == before


def test_explicit_past_compound_does_not_wait_for_model(context):
    def forbidden(*args):
        pytest.fail('Fully explicit compound must not call a model')
    r = turn(context, turn(context), '아까 소금 2g 넣고 설탕 3g 넣었어', interpret=forbidden)
    assert [(c['ingredient_id'], c['operation'], c['quantity']) for c in r['state']['capture']['changes']] == [
        (1, 'set', 2), (2, 'set', 3)]


def test_explicit_restatement_replaces_only_matching_previous_record(context):
    def forbidden(*args):
        pytest.fail('Explicit restatement must not call a model')
    r = turn(context, turn(context), '소금 2g 더 넣었어')
    r = turn(context, r, '아까 소금 2g이라고 했는데 설탕 3g 추가한 거야', interpret=forbidden)
    changes = r['state']['capture']['changes']
    assert [(c['ingredient_id'], c['operation'], c['quantity']) for c in changes] == [(2, 'add', 3)]


def test_named_quantity_retarget_preserves_other_records_and_basis(context):
    def forbidden(*args):
        pytest.fail('Named quantity correction must not call a model')
    r = turn(context, turn(context), '설탕 5g 넣었어')
    r = turn(context, r, '소금 2g 더 넣었어')
    r = turn(context, r, '아까 그거 민수 것은 3g으로 수정해줘', interpret=forbidden)
    changes = r['state']['capture']['changes']
    assert [(c['ingredient_id'], c['member_id'], c['operation'], c['quantity']) for c in changes] == [
        (2, None, 'set', 5), (1, 9, 'add', 3)]


@pytest.mark.parametrize('text', [
    '아까 소금 4g이라고 했는데 설탕 3g 추가한 거야',
    '아까 소금 2ml이라고 했는데 설탕 3g 추가한 거야',
    '아까 소금 2g이라고 했는데 설탕 3g 추가해도 돼?',
    '아까 소금 2g이라고 했는데 설탕 -3g 추가한 거야',
    '아까 그거 엄마 것은 3g으로 수정해줘',
    '아까 그거 민수 것은 3g인지 4g인지 모르겠어',
])
def test_uncertain_explicit_shortcuts_keep_previous_changes(context, text):
    r = turn(context, turn(context), '소금 2g 더 넣었어')
    before = deepcopy(r['state']['capture']['changes'])
    assert turn(context, r, text)['state']['capture']['changes'] == before


def test_quantity_retarget_does_not_overwrite_existing_personal_record(context):
    r = turn(context, turn(context), '민수 것에는 소금 8g 넣었어')
    r = turn(context, r, '소금 2g 더 넣었어')
    before = deepcopy(r['state']['capture']['changes'])
    assert turn(context, r, '아까 그거 민수 것은 3g으로 수정해줘')['state']['capture']['changes'] == before


def test_unregistered_family_does_not_wait_for_a_model_that_cannot_map_it(context):
    def forbidden(*args):
        pytest.fail('Unmapped family role must request a name locally')
    r = turn(context, turn(context), '소금 2g 더 넣었어')
    before = deepcopy(r['state']['capture']['changes'])
    out = turn(context, r, '아까 그거 엄마 것은 3g으로 수정해줘', interpret=forbidden)
    assert out['state']['capture']['changes'] == before
    assert out['reason_code'] == 'context_required'


@pytest.mark.parametrize('old_amount',['4g','2ml'])
def test_model_cannot_override_a_mismatched_explicit_source_amount(context,monkeypatch,old_amount):
    calls = mock_model(monkeypatch, {'intent':'correct','changes':[
        {'ingredient_ref':'i1','correction_source_ref':'i0','operation':'add','quantity_text':'3g'}]})
    r = turn(context, turn(context), '소금 2g 더 넣었어')
    before = deepcopy(r['state']['capture']['changes'])
    r = turn(context, r, f'방금 소금 {old_amount}이라고 했는데 설탕 3g 추가한 거야', interpret=ai.understand_capture)
    assert len(calls) == 1
    assert r['state']['capture']['changes'] == before


def test_family_role_shortcut_does_not_match_a_food_name(context,monkeypatch):
    context['ingredients'].append({'ingredient_id':5,'name':'아이스크림','aliases':['아이스크림']})
    calls = mock_model(monkeypatch, {'intent':'record','changes':[
        {'ingredient_ref':'i0','operation':'set','quantity_text':'2g'},
        {'ingredient_ref':'i1','operation':'set','quantity_text':'3g'}]})
    r = turn(context, turn(context), '방금 소금 2g 넣고 아이스크림 3g 넣었어', interpret=ai.understand_capture)
    assert len(calls) == 1
    # This probe checks only the new early role guard. Existing conservative
    # model-family validation remains independent and can still request review.
    assert r['effect'] == 'none'


@pytest.mark.parametrize('prefix',['안','절대 안','아닌데'])
def test_past_compound_does_not_drop_an_unparsed_prefix(context,prefix):
    r = turn(context, turn(context), '소금 5g 넣었어')
    before = deepcopy(r['state']['capture']['changes'])
    r = turn(context, r, f'아까 {prefix} 소금 2g 넣고 설탕 3g 넣었어')
    assert r['state']['capture']['changes'] == before
