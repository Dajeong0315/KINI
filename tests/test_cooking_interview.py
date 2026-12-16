"""Interview behavior and isolated SQLite HTTP persistence, no model/network calls."""
from copy import deepcopy
import json
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError

from app.services.cooking_dialogue import advance, DialogueRequest
from app.services.cooking_capture import Capture, Change
from app.services.lg_kini_api import CookingDialogueInput, CookingState, CookingDraft
from app.services.lg_kini_repository import Repository
from app.services.lg_kini_cooking_review import materialize
from test_lg_kini_contract import db, http, ACCOUNT, PERSON, OTHER, request_conditions


@pytest.fixture
def context():
    return {'session_id': 17, 'version': 'a'*64, 'ingredients': [
        {'ingredient_id': 1, 'name': '소금', 'aliases': ['소금']},
        {'ingredient_id': 2, 'name': '설탕', 'aliases': ['설탕']},
        {'ingredient_id': 3, 'name': '땅콩', 'aliases': ['땅콩']}],
        'blocked_ids': [3], 'participants': [{'id': 9, 'name': '첫째'}],
        'steps': [], 'source': {}, 'recipe_changed': False}


def turn(context, state=None, text='', action='utterance'):
    return advance(context, DialogueRequest(request_id='interview', purpose='change_tracking',
        action='start' if state is None else action, text='' if state is None or action!='utterance' else text,
        state=state))


def next_turn(context, response, text='', action='utterance'):
    return turn(context, DialogueRequest.model_fields['state'].annotation.__args__[0].model_validate(response['state']), text, action)


def test_changes_acknowledge_questions_do_not_mutate_and_amount_waits(context):
    start=turn(context)
    changed=next_turn(context,start,'소금 좀 더 넣었어')
    assert '소금 추가' in changed['answer'] and '조리 완료' in changed['answer']
    assert changed['state']['capture']['changes'][0]['quantity'] is None
    assert changed['reason_code'] is None
    question=next_turn(context,changed,'설탕 넣어도 돼?')
    assert question['answer'] and question['state']['capture']==changed['state']['capture']
    assert question['state']['conversation_context']['recent_turns'][-2]['text']=='설탕 넣어도 돼?'
    silent=next_turn(context,question,action='silence')
    assert silent['answer']=='' and silent['state']['mode']=='listening'


@pytest.mark.parametrize('text', [
    '포장 두부 씻어서 써야해? 아니면 그냥 써도 돼?',
    '포장두부 씻어야 돼',
    '두부 안 헹구고 바로 써도 되나요',
])
def test_preparation_question_and_followup_do_not_change_draft(context, text):
    context['ingredients'].append({'ingredient_id':4, 'name':'두부'})
    changed = next_turn(context, turn(context), '소금 2g 추가했어')
    answer = next_turn(context, changed, text)
    assert '헹구지 않아도' in answer['answer'] and '포장수' in answer['answer']
    followup = next_turn(context, answer, '그럼 포장 안에 물은 어떻게 해?')
    assert '포장수는 버려' in followup['answer']
    for result in (answer, followup):
        assert result['state']['capture'] == changed['state']['capture']
        assert result['effect'] == 'none' and result['persisted'] is False
        assert result['reason_code'] is None and result['audio']['speak']


def test_help_after_change_uses_relevant_recipe_step_and_record(context):
    context['steps'] = ['물을 끓여 줘.', '물이 끓으면 설탕을 넣어 줘.']
    changed = next_turn(context, turn(context), '소금 2g 추가했어')
    for text, phrase in [('설탕은 언제 넣어', '변경 전 레시피 2단계'),
                         ('소금 얼마나 추가했지?', '추가 2g'),
                         ('국물이 너무 짜', '조금씩'),
                         ('소스가 너무 묽은데?', '졸여')]:
        result = next_turn(context, changed, text)
        assert phrase in result['answer']
        assert result['state']['capture'] == changed['state']['capture']
        assert result['effect'] == 'none'
    removed = next_turn(context, changed, '설탕 뺐어')
    assert '제외' in next_turn(context, removed, '설탕은 언제 넣어?')['answer']


def test_question_can_select_evidence_after_change_but_not_generate_instructions(context):
    context['steps'] = ['중불로 볶아 줘.']
    changed = next_turn(context, turn(context), '소금 좀 더 넣었어')
    review = next_turn(context, changed, action='complete')
    assert '중불' in next_turn(context, review, '불 세기는 어느 정도가 좋아?')['answer']
    request = DialogueRequest(request_id='heat', purpose='change_tracking', action='utterance',
                              state=review['state'], text='팬은 얼마나 뜨겁게 해야 해?')
    for selection in [0, -1, True, 'made-up instruction']:
        result = advance(context, request, select_step=lambda *_: selection)
        if type(selection) is int and selection == 0:
            assert '변경 전' in result['answer'] and '중불' in result['answer']
        else:
            assert result['reason_code'] == 'question_not_grounded'
            assert 'made-up' not in result['answer']
        assert result['state']['capture'] == review['state']['capture']
        assert result['state']['conversation_context']['pending_question']['ingredient_id'] == 1


def test_safety_is_checked_before_preparation_and_recipe_help(context):
    context['ingredients'].append({'ingredient_id':4, 'name':'두부'})
    previous = next_turn(context, turn(context), '소금 2g 추가했어')
    for text in ['두부에서 쉰내가 나는데 씻어서 써도 돼?', '포장 두부 기한 지났는데 그냥 써도 돼?', '땅콩 물기 빼도 돼?']:
        result = next_turn(context, previous, text)
        assert result['reason_code'] == 'safety_confirmation_required'
        assert result['state']['capture'] == previous['state']['capture']
    context['blocked_ids'].append(4)
    assert next_turn(context, previous, '포장두부 씻어야 해')['reason_code'] == 'safety_confirmation_required'


def test_planned_use_summary_correction_and_explicit_confirmation(context):
    result=next_turn(context,turn(context),'소금 2g 넣을게')
    assert result['state']['capture']['changes'][0]['planned']
    result=next_turn(context,result,'아까 소금이 아니라 설탕이었어')
    change=result['state']['capture']['changes'][0]
    assert change['ingredient_id']==2 and change['quantity']==2
    result=next_turn(context,result,'요리 끝났어')
    assert result['state']['mode']=='reviewing' and result['audio']['listen']
    assert '레시피대로' in result['answer']
    result=next_turn(context,result,'맞아, 저장해')
    assert result['effect']=='save_cooking_review' and not result['persisted']
    assert not result['state']['capture']['changes'][0]['planned']


@pytest.mark.parametrize('text,operation,amount,unit', [
    ('소금 3g 추가해줘','add',3,'g'), ('소금 3그램 추가했어','add',3,'g'),
    ('소금 3g','set',3,'g'), ('소금 3g 넣어','set',3,'g'),
    ('소금 한 스푼 넣어줘','set',1,'스푼'), ('소금 한 숟가락 추가해 주세요','add',1,'숟가락'),
    ('소금 반 종이컵 넣었어','set',0.5,'종이컵'), ('소금 조금 넣었어','set',None,None),
])
def test_cooking_voice_and_text_entries(context, text, operation, amount, unit):
    context['ingredients'].append({'ingredient_id':4, 'name':'조'})
    result = next_turn(context, turn(context), text)
    change, = result['state']['capture']['changes']
    assert (change['ingredient_id'],change['operation'],change['quantity'],change['unit']) == (1,operation,amount,unit)
    assert '소금' in result['answer'] and (unit or '조리 완료') in result['answer']
    assert not result['persisted']


def test_short_additions_and_questions_preserve_prior_amount(context):
    first = next_turn(context, turn(context), '소금 3g')
    total = next_turn(context, first, '소금 2g 추가해 줘')
    assert total['state']['capture']['changes'][0]['quantity'] == 5
    assert next_turn(context, first, '소금 2g 더 넣어')['state']['capture']['changes'][0]['quantity'] == 5
    for text in ['소금 2g 추가해도 돼?', '소금 2g 추가하면 어때', '소금 2g 추가하지 마', '소금 3g 넣어?',
                 '소금 2g 더 넣어?', '소금 넣지 마', '소금 빼지마', '소금']:
        reply = next_turn(context,total,text)
        assert reply['answer'] and reply['state']['capture']['changes'] == total['state']['capture']['changes']
    assert next_turn(context, total, '땅콩 2g 추가해줘')['reason_code'] == 'safety_confirmation_required'


def test_ingredient_list_with_one_final_verb(context):
    context['ingredients'].append({'ingredient_id':4, 'name':'달걀'})
    result = next_turn(context, turn(context), '계란 두 개랑 소금 3g 추가해줘')
    assert [(c['ingredient_id'],c['quantity'],c['operation']) for c in result['state']['capture']['changes']] == [
        (4,2,'add'),(1,3,'add')]
    assert '달걀' in result['answer'] and '소금' in result['answer']


def test_unknown_ingredient_asks_now_safety_warns_now_and_no_raw_text_in_capture(context):
    start=turn(context)
    missing=next_turn(context,start,'들깨 넣었어')
    assert missing['reason_code']=='ingredient_required'
    blocked=next_turn(context,start,'땅콩 넣을게')
    assert blocked['reason_code']=='safety_confirmation_required'
    assert blocked['state']['capture']['changes']==[]
    assert '땅콩 넣을게' not in json.dumps(blocked['state']['capture'],ensure_ascii=False)
    assert len(blocked['state']['conversation_context']['recent_turns'])<=6


def test_pause_silence_connection_gap_and_review_quantity_reply(context):
    r=next_turn(context,turn(context),'소금 더 넣었어')
    r=next_turn(context,r,action='pause')
    paused=next_turn(context,r,'설탕 넣었어')
    assert paused['state']==r['state']
    r=next_turn(context,paused,action='resume')
    r=next_turn(context,r,action='connection_gap')
    r=next_turn(context,r,action='complete')
    assert r['state']['capture']['missing_segments']==1
    r=next_turn(context,r,'소금 3g')
    assert r['state']['capture']['changes'][0]['quantity']==3
    assert r['state']['capture']['changes'][0]['operation']=='add'


def test_replacement_excludes_source_only_and_warns_for_unsafe_target(context):
    result=next_turn(context,turn(context),'소금 빼고 설탕 2g 넣었어')
    changes=result['state']['capture']['changes']
    assert [(c['ingredient_id'],c['operation']) for c in changes]==[(1,'exclude'),(2,'set')]
    assert changes[1]['quantity']==2
    unsafe=next_turn(context,turn(context),'소금 빼고 땅콩 넣었어')
    assert unsafe['reason_code']=='safety_confirmation_required'
    assert unsafe['state']['capture']['changes']==[]


def test_correction_preserves_planned_use_until_review_confirmation(context):
    result=next_turn(context,turn(context),'소금 2g 넣을게')
    result=next_turn(context,result,'소금이 아니라 설탕이었어')
    assert result['state']['capture']['changes'][0]['planned']


def test_family_target_unknown_is_not_silently_assigned(context):
    r=next_turn(context,turn(context),'아이 것에는 소금 뺐어')
    assert r['state']['capture']['changes'][0]['target_unknown']
    r=next_turn(context,r,action='complete')
    r=next_turn(context,r,'맞아 저장해')
    assert r['effect']=='none' and r['reason_code']=='review_incomplete'


def test_opaque_ids_work_without_loosening_legacy_quantity_models(context):
    context=deepcopy(context); context['session_id']=str(uuid4()); context['participants']=[]
    context['ingredients'][0]['ingredient_id']='ingredient:salt'
    value=CookingDialogueInput(request_id='opaque',purpose='change_tracking',action='start')
    r=advance(context,value,state_factory=CookingState,quantity_factory=CookingDraft)
    value=CookingDialogueInput(request_id='opaque-2',purpose='change_tracking',action='utterance',text='소금 1g 넣었어',state=r['state'])
    r=advance(context,value,state_factory=CookingState,quantity_factory=CookingDraft)
    assert r['state']['capture']['changes'][0]['ingredient_id']=='ingredient:salt'


def seed_cooking(db, client, headers):
    response=client.patch(f'/api/households/{ACCOUNT}/members/{PERSON}',headers=headers,json={'habitual_servings':.5})
    assert response.status_code==200
    response=client.post('/api/recommendations',headers=headers,json=request_conditions())
    assert response.status_code==201
    candidate=response.json['recommendations'][0]
    cooking=client.post('/api/cooking-sessions',headers=headers,json={'confirmed':True,
        'recommendation_request_id':response.json['request_id'],'recipe_id':candidate['recipe_id']})
    assert cooking.status_code==201
    return cooking.json


def test_cooking_completion_opens_review_without_reading_ingredient_photos(http, db):
    client, headers = http
    cooking = seed_cooking(db, client, headers)
    path = f"/api/cooking-sessions/{cooking['id']}/dialogue"
    db.execute('ALTER TABLE public.ingredients ADD COLUMN image_bytes BLOB')
    db.execute('UPDATE public.ingredients SET image_bytes=?', (b'ingredient photo',))
    db.connection.commit()
    started = client.post(path, headers=headers, json={
        'request_id': 'start', 'purpose': 'change_tracking', 'action': 'start',
    })
    assert started.status_code == 200
    state = started.json['state']
    queries = []
    db.connection.set_trace_callback(queries.append)
    try:
        completed = client.post(path, headers=headers, json={
            'request_id': 'complete', 'purpose': 'change_tracking', 'action': 'complete', 'state': state,
        })
    finally:
        db.connection.set_trace_callback(None)
    assert completed.status_code == 200
    assert [query for query in queries if 'FROM public.ingredients' in query] == [
        "SELECT name FROM public.ingredients WHERE id='ingredient:bean'",
        'SELECT id,name FROM public.ingredients ORDER BY id',
    ]
    assert completed.json['state']['capture']['phase'] == 'review'
    assert completed.json['state']['capture']['participant_ids'] == [PERSON]
    assert completed.json['state']['context_version'] == state['context_version']
    assert completed.json['effect'] == 'review_usage'
    assert completed.json['persisted'] is False


def test_profile_amount_validation_and_preservation(http,db):
    client,headers=http
    before=dict(db.execute('SELECT * FROM kini_private.members WHERE id=?',(PERSON,)).fetchone())
    path=f'/api/households/{ACCOUNT}/members/{PERSON}'
    for invalid in [0,-1,11,True,'1',float('nan'),float('inf')]:
        assert client.patch(path,headers=headers,json={'habitual_servings':invalid}).status_code==400
    r=client.patch(path,headers=headers,json={'habitual_servings':2})
    assert r.status_code==200 and r.json['habitual_servings']==2
    after=dict(db.execute('SELECT * FROM kini_private.members WHERE id=?',(PERSON,)).fetchone())
    assert {k:v for k,v in before.items() if k not in {'profile','updated_at'}}=={k:v for k,v in after.items() if k not in {'profile','updated_at'}}


@pytest.mark.parametrize('supplied', [{}, {'habitual_servings':None}, {'habitual_servings':.5}, {'habitual_servings':1.5}])
def test_new_member_servings_default_and_custom_value_persist(http,db,supplied):
    client,headers=http
    response=client.post(f'/api/households/{ACCOUNT}/members',headers=headers,
        json={'name':'합성 구성원','age':30,**supplied})
    expected=supplied.get('habitual_servings') or 1
    assert response.status_code==201 and response.json['habitual_servings']==expected
    stored=json.loads(db.execute('SELECT profile FROM kini_private.members WHERE id=?',(response.json['id'],)).fetchone()[0])
    assert stored['habitual_servings']==expected


def test_servings_edit_reload_preserve_and_reset(http,db):
    client,headers=http
    path=f'/api/households/{ACCOUNT}/members/{PERSON}'
    assert client.patch(path,headers=headers,json={'habitual_servings':.5}).json['habitual_servings']==.5
    assert Repository(db,ACCOUNT).members([PERSON])[0]['habitual_servings']==.5
    assert client.patch(path,headers=headers,json={'name':'변경한 호칭'}).json['habitual_servings']==.5
    assert client.patch(path,headers=headers,json={'habitual_servings':None}).json['habitual_servings']==1
    assert json.loads(db.execute('SELECT profile FROM kini_private.members WHERE id=?',(PERSON,)).fetchone()[0])['habitual_servings']==1


@pytest.mark.parametrize('physical',[{}, {'habitual_servings':None}])
def test_unconfigured_servings_read_default_without_write_and_persist_on_save(http,db,physical):
    client,headers=http
    db.execute('UPDATE kini_private.members SET profile=? WHERE id=?',(json.dumps(physical),PERSON))
    before=db.connection.total_changes
    assert Repository(db,ACCOUNT).members([PERSON])[0]['habitual_servings']==1
    assert db.connection.total_changes==before
    response=client.patch(f'/api/households/{ACCOUNT}/members/{PERSON}',headers=headers,json={'name':'합성 호칭'})
    assert response.status_code==200 and response.json['habitual_servings']==1
    assert json.loads(db.execute('SELECT profile FROM kini_private.members WHERE id=?',(PERSON,)).fetchone()[0])['habitual_servings']==1


def test_save_review_then_eat_once_unknown_amount_and_other_household(http,db,monkeypatch):
    from app.services import lg_kini_cooking_review as service
    client,headers=http; cooking=seed_cooking(db,client,headers)
    monkeypatch.setattr(service,'deduct_known_usage',lambda *args:([],[{'reason':'synthetic_quantity_pending'}]))
    path=f"/api/cooking-sessions/{cooking['id']}"
    state=client.post(path+'/dialogue',headers=headers,json={'request_id':'start','purpose':'change_tracking','action':'start'}).json['state']
    response=client.post(path+'/dialogue',headers=headers,json={'request_id':'change','purpose':'change_tracking','action':'utterance','text':'콩 더 넣었어','state':state})
    state=response.json['state']
    state=client.post(path+'/dialogue',headers=headers,json={'request_id':'end','purpose':'change_tracking','action':'complete','state':state}).json['state']
    body={'confirmed':True,'request_id':str(uuid4()),'context_version':state['context_version'],'capture':state['capture']}
    saved=client.post(path+'/review',headers=headers,json=body)
    assert saved.status_code==200 and saved.json['status']=='cooking_saved'
    assert db.execute('SELECT count(*) FROM kini_private.meals').fetchone()[0]==0
    assert saved.json['review']['portions'][0]['nutrition']['energy_kcal'] is None
    assert client.post(path+'/review',headers=headers,json=body).json['replayed']
    assert client.get(path,headers=headers).json['cooking_review']
    assert client.post(path+'/ingredients',headers=headers,json={'ingredient':'콩','quantity_g':100}).status_code==400
    eat={'confirmed':True,'request_id':str(uuid4()),'eaten_at':'2026-12-07T12:00:00+09:00'}
    done=client.post(path+'/eat',headers=headers,json=eat)
    assert done.status_code==201 and done.json['record_ids']
    assert client.post(path+'/eat',headers=headers,json=eat).json['replayed']
    assert db.execute('SELECT count(*) FROM kini_private.meals').fetchone()[0]==1
    item=json.loads(db.execute('SELECT items FROM kini_private.meals').fetchone()[0])[0]
    assert str(UUID(item['id']))==item['id']
    assert 'fiber_g' not in item['nutrition'] and len(item['nutrition'])==6
    assert item['additional_nutrition']['fiber_g']['amount'] is None
    assert item['nutrition']['energy_kcal']['amount'] is None
    assert item['estimate']['label']=='프로필 기준 추정 섭취량'
    db.execute('UPDATE kini_private.cooking_sessions SET account_id=?',(OTHER,))
    assert client.get(path,headers=headers).status_code==403


def test_eat_reports_existing_meal_without_completing_session(http,db):
    client,headers=http; cooking=seed_cooking(db,client,headers)
    path=f"/api/cooking-sessions/{cooking['id']}"
    state=client.post(path+'/dialogue',headers=headers,json={
        'request_id':'start','purpose':'change_tracking','action':'start'}).json['state']
    state=client.post(path+'/dialogue',headers=headers,json={
        'request_id':'end','purpose':'change_tracking','action':'complete','state':state}).json['state']
    saved=client.post(path+'/review',headers=headers,json={
        'confirmed':True,'request_id':str(uuid4()),'context_version':state['context_version'],
        'capture':state['capture']})
    assert saved.status_code==200, saved.json
    db.execute("INSERT INTO kini_private.meals(account_id,member_id,meal_date,meal_slot,status,items) "
               "VALUES (?,?,?,'dinner','confirmed','[]')",(ACCOUNT,PERSON,'2026-12-07'))
    db.connection.commit()
    response=client.post(path+'/eat',headers=headers,json={
        'confirmed':True,'request_id':str(uuid4()),'eaten_at':'2026-12-07T12:00:00+09:00'})
    assert response.status_code==409
    assert response.json=={'code':'meal_already_recorded',
                           'error':'이미 기록한 끼니입니다. 기존 기록을 수정해 주세요.'}
    assert db.execute('SELECT count(*) FROM kini_private.meals').fetchone()[0]==1
    assert client.get(path,headers=headers).json['status']=='active'


@pytest.mark.parametrize('physical',[{}, {'habitual_servings':None}])
def test_missing_profile_quantity_uses_one_serving_weight(http,db,physical):
    client,headers=http;cooking=seed_cooking(db,client,headers)
    db.execute('UPDATE kini_private.members SET profile=? WHERE id=?',(json.dumps(physical),PERSON))
    repo=Repository(db,ACCOUNT)
    review=materialize(repo,cooking,Capture(phase='review',participant_ids=[PERSON]))
    assert review['portions'][0]['weight']==1
    assert review['portions'][0]['servings']==cooking['planned_servings']


@pytest.mark.parametrize('invalid',[0,-1,11,True,'1'])
def test_invalid_stored_profile_quantity_still_blocks_estimation(http,db,invalid):
    client,headers=http;cooking=seed_cooking(db,client,headers)
    db.execute('UPDATE kini_private.members SET profile=? WHERE id=?',(json.dumps({'habitual_servings':invalid}),PERSON))
    repo=Repository(db,ACCOUNT)
    with pytest.raises(ValueError,match='평소 식사량'):
        materialize(repo,cooking,Capture(phase='review',participant_ids=[PERSON]))


def test_invalid_profile_quantity_requires_confirmation_and_refresh(http,db):
    client,headers=http;cooking=seed_cooking(db,client,headers)
    db.execute('UPDATE kini_private.members SET profile=? WHERE id=?',(json.dumps({'habitual_servings':0}),PERSON))
    path = f"/api/cooking-sessions/{cooking['id']}"
    dialogue = {'purpose': 'change_tracking'}
    state = client.post(path + '/dialogue', headers=headers,
                        json={**dialogue, 'request_id': 'start', 'action': 'start'}).json['state']
    state = client.post(path + '/dialogue', headers=headers,
                        json={**dialogue, 'request_id': 'end', 'action': 'complete', 'state': state}).json['state']
    state['capture'].update(leftover_ratio=.25, leftover_declared=True)
    body = {'confirmed': True, 'request_id': str(uuid4()), 'context_version': state['context_version'],
            'capture': state['capture']}
    missing = client.post(path + '/review', headers=headers, json=body)
    assert missing.status_code == 400
    assert missing.json['code'] == 'cooking_review_servings_required'
    assert '평소 식사량' in missing.json['error']
    assert client.get(path, headers=headers).json['cooking_review'] is None

    assert client.patch(f'/api/households/{ACCOUNT}/members/{PERSON}', headers=headers,
                        json={'habitual_servings': .5}).status_code == 200
    stale = client.post(path + '/review', headers=headers, json=body)
    assert stale.status_code == 409 and stale.json['code'] == 'cooking_review_context_changed'
    fresh = client.post(path + '/dialogue', headers=headers,
                        json={**dialogue, 'request_id': 'refresh-start', 'action': 'start'}).json['state']
    fresh['capture'] = state['capture']
    checked = client.post(path + '/dialogue', headers=headers,
                          json={**dialogue, 'request_id': 'refresh-review', 'action': 'complete', 'state': fresh}).json['state']
    saved = client.post(path + '/review', headers=headers, json={**body, 'context_version': checked['context_version'],
                        'capture': checked['capture']})
    assert saved.status_code == 200
    assert saved.json['review']['portions'][0]['weight'] == .5
    assert saved.json['review']['leftover_ratio'] == .25


def test_weighted_portions_leftover_and_personal_exclusion(db):
    person2=str(uuid4())
    db.execute('UPDATE kini_private.members SET profile=? WHERE id=?',(json.dumps({'habitual_servings':.5}),PERSON))
    db.execute('INSERT INTO kini_private.members(id,account_id,name,age,profile) VALUES (?,?,?,?,?)',
        (person2,ACCOUNT,'다른 가족',30,json.dumps({'habitual_servings':1})))
    request_id=str(uuid4())
    db.execute('INSERT INTO kini_private.recommendations(id,account_id,participant_ids,conditions,candidates,status) VALUES (?,?,?,?,?,?)',
        (request_id,ACCOUNT,json.dumps([PERSON,person2]),json.dumps({'meal_type':'dinner'}),'[]','completed'))
    draft={'request_id':request_id,'planned_servings':3,'ingredients':[{'ingredient_id':'ingredient:bean','name':'콩','quantity_g':300}]}
    capture=Capture(phase='review',participant_ids=[PERSON,person2],leftover_ratio=.5,leftover_declared=True)
    result=materialize(Repository(db,ACCOUNT),draft,capture)
    assert [p['servings'] for p in result['portions']]==[.5,1]
    assert [p['nutrition']['energy_kcal'] for p in result['portions']]==[50,100]
    capture.changes=[Change(ingredient_id='ingredient:bean',member_id=PERSON,operation='exclude')]
    result=materialize(Repository(db,ACCOUNT),draft,capture)
    assert result['portions'][0]['nutrition']['energy_kcal']==0
    assert result['portions'][1]['nutrition']['energy_kcal']==100
    assert result['usage'][0]['quantity_g']==200


def test_published_nutrition_uses_deltas_for_changed_ingredients(http, db):
    client, headers = http
    salt = 'ingredient:salt'
    db.execute('INSERT INTO public.ingredients(id,name,category,nutrition,details,storage_type) VALUES (?,?,?,?,?,?)', (salt, '소금', 'seasoning', json.dumps({
        '기준량': 100, '기준단위': 'g', '열량_kcal': 0, '단백질_g': 0, '나트륨_mg': 40000,
    }), '{}', 'ambient'))
    db.execute('UPDATE public.recipes SET ingredients=?', (json.dumps([
        {'식자재ID': 'ingredient:bean', '이름': '콩', '중량_g': 200},
        {'식자재ID': salt, '이름': '소금', '원문': '소금 약간'},
    ]),))
    draft = seed_cooking(db, client, headers)
    repo = Repository(db, ACCOUNT)
    capture = Capture(phase='review', participant_ids=[PERSON], leftover_ratio=.5, leftover_declared=True)
    capture.changes = [Change(ingredient_id=salt, operation='add', quantity=.5, unit='g')]
    added = materialize(repo, draft, capture)['portions'][0]
    assert added['nutrition_source'] == 'published_recipe_adjusted'
    assert added['nutrition']['energy_kcal'] == 100 and added['nutrition']['sodium_mg'] == 125
    assert added['nutrition']['protein_g'] == 10 and added['nutrition']['fat_g'] is None
    assert next(line for line in added['ingredients'] if line['ingredient_id'] == salt)['quantity_g'] is None

    capture.changes = [Change(ingredient_id='ingredient:bean', operation='set', quantity=80, unit='g')]
    changed = materialize(repo, draft, capture)['portions'][0]
    assert changed['nutrition']['energy_kcal'] == 90 and changed['nutrition']['sodium_mg'] == 25

    capture.changes = [Change(ingredient_id=salt, operation='exclude')]
    excluded = materialize(repo, draft, capture)['portions'][0]
    assert excluded['nutrition']['energy_kcal'] == 100 and excluded['nutrition']['sodium_mg'] is None


@pytest.mark.parametrize('changes_recorded, saved_weight, expected', [(False, 100, 100), (True, 100, None), (False, 80, None)])
def test_legacy_meal_fills_only_pending_unmodified_recipe_values(http, db, changes_recorded, saved_weight, expected):
    from app.services.lg_kini_cooking_review import KEY
    from app.services.lg_kini_repository import meal_snapshot

    client, headers = http
    draft = seed_cooking(db, client, headers)
    original_lines = draft['ingredients']
    saved_lines = deepcopy(original_lines)
    saved_lines[0][KEY] = {'changes': [{}] if changes_recorded else []}
    db.execute("UPDATE kini_private.cooking_sessions SET status='completed',ingredients=? WHERE id=?",
               (json.dumps(saved_lines), draft['id']))
    item = meal_snapshot(str(uuid4()), draft['menu_name'], .5, 'servings', {'fat_g': 1.5},
                         recipe_ref=draft['recipe_ref'], basis={'source': 'previous_calculation'})
    migrated = [{**original_lines[0], 'ingredient_id': 'ingredient:renamed-bean', 'quantity_g': saved_weight}]
    item.update(cooking_session_id=draft['id'], ingredients=migrated,
                estimate={'ratio': 1, 'leftover_ratio': .5, 'policy_version': 'cooking-profile-estimate-v1'})
    record_id = str(uuid4())
    stored = json.dumps([item])
    db.execute('''INSERT INTO kini_private.meals(id,account_id,member_id,meal_date,meal_slot,status,items)
        VALUES (?,?,?,'2026-12-08','dinner','confirmed',?)''', (record_id, ACCOUNT, PERSON, stored))
    db.execute("UPDATE public.recipes SET nutrition='{}'")
    reply = client.get('/api/meal-records/' + record_id, headers=headers)
    assert reply.status_code == 200
    totals = reply.json['nutrition_totals']
    assert totals['energy_kcal'] == expected
    assert totals['fat_g'] == 1.5
    assert reply.json['items'][0]['estimate'].get('nutrition_source') == (
        None if expected is None else 'published_recipe_fallback')
    assert db.execute('SELECT items FROM kini_private.meals WHERE id=?', (record_id,)).fetchone()[0] == stored
    from datetime import date
    from app.services.lg_kini_nutrition_recalc import recalculate
    repo = Repository(db, ACCOUNT)
    result = recalculate(repo, date(2026,12,8), date(2026,12,8))
    assert result['candidate_records'] == (1 if expected is not None else 0)
    assert db.execute('SELECT items FROM kini_private.meals WHERE id=?', (record_id,)).fetchone()[0] == stored
    recalculate(repo, date(2026,12,8), date(2026,12,8), apply=True)
    saved = repo.meals('2026-12-08','2026-12-08')[0]
    assert saved['revision'] == (2 if expected is not None else 1)
    assert saved['items'][0]['nutrition']['fat_g']['amount'] == 1.5
    assert recalculate(repo,date(2026,12,8),date(2026,12,8),apply=True)['candidate_records'] == 0


@pytest.mark.parametrize('text',['설탕 넣자','설탕 더 넣어','설탕 넣으면 어때?','요리 끝났어?'])
def test_suggestions_and_question_shaped_completion_do_not_change_state(context,text):
    start=turn(context)
    result=next_turn(context,start,text)
    assert result['state']['capture']==start['state']['capture'] and result['effect']=='none'


def test_question_shaped_save_is_never_confirmation(context):
    review=next_turn(context,turn(context),action='complete')
    result=next_turn(context,review,'맞아 저장해?')
    assert result['effect']=='none' and result['state']['capture']['phase']=='review'


def test_substitution_without_source_requires_review_selection(context):
    result=next_turn(context,turn(context),'설탕으로 바꿔 넣을게')
    assert result['state']['capture']['changes'][0]['replacement_source_unknown']
    result=next_turn(context,result,action='complete')
    assert next_turn(context,result,'맞아 저장해')['reason_code']=='review_incomplete'


@pytest.mark.parametrize('text',['소금 안 넣었어','소금 넣지 않았어','소금 뺐어'])
def test_explicit_non_use_is_exclusion_not_positive_use(context,text):
    result=next_turn(context,turn(context),text)
    change=result['state']['capture']['changes'][0]
    assert change['operation']=='exclude' and change['quantity'] is None


def test_original_mass_unit_is_retained_and_ambiguous_range_is_not_a_number(context):
    result=next_turn(context,turn(context),'소금 1kg 넣었어')
    c=result['state']['capture']['changes'][0]
    assert c['quantity']==1 and c['unit']=='kg'
    result=next_turn(context,turn(context),'소금 1~2g 넣었어')
    assert result['state']['capture']['changes'][0]['quantity'] is None


def test_cooking_uses_existing_A_journal_once_without_meal_writes(http,db,monkeypatch):
    client,headers=http;cooking=seed_cooking(db,client,headers)
    stock=str(uuid4()); journal=[];original=db.execute
    db.execute('INSERT INTO kini_private.inventory_items(id,account_id,ingredient_id,name,quantity,unit) VALUES (?,?,?,?,?,?)',
        (stock,ACCOUNT,'ingredient:bean','콩',500,'g'))
    def execute(sql,params=()):
        if 'pg_advisory_xact_lock' in sql:return original('SELECT 1')
        if 'apply_inventory_event' in sql:
            account,key,fingerprint,cooking_id,lines=params
            assert account==ACCOUNT and cooking_id==cooking['id']
            lines=json.loads(lines);journal.append(lines)
            for line in lines:
                assert line['delta']<0 and line['after']==line['before']+line['delta']
                original('UPDATE kini_private.inventory_items SET quantity=? WHERE account_id=? AND id=?',(line['after'],account,line['inventory_item_id']))
            eid=str(uuid4())
            original('INSERT INTO kini_private.inventory_events(id,account_id,request_key,payload_hash,event_type,status,items,cooking_session_id,applied_at) VALUES (?,?,?,?,?,?,?,?,CURRENT_TIMESTAMP)',
                (eid,account,key,fingerprint,'cooking','applied',json.dumps(lines),cooking_id))
            return original('SELECT ? AS event_id',(eid,))
        return original(sql,params)
    monkeypatch.setattr(db,'execute',execute)
    path=f"/api/cooking-sessions/{cooking['id']}"
    state=client.post(path+'/dialogue',headers=headers,json={'request_id':'start','purpose':'change_tracking','action':'start'}).json['state']
    state=client.post(path+'/dialogue',headers=headers,json={'request_id':'review','purpose':'change_tracking','action':'complete','state':state}).json['state']
    body={'confirmed':True,'request_id':str(uuid4()),'context_version':state['context_version'],'capture':state['capture']}
    response=client.post(path+'/review',headers=headers,json=body)
    assert response.status_code==200 and len(journal)==1
    quantity=original('SELECT quantity FROM kini_private.inventory_items WHERE id=?',(stock,)).fetchone()[0]
    assert quantity<500
    assert client.post(path+'/review',headers=headers,json=body).json['replayed']
    assert len(journal)==1 and original('SELECT count(*) FROM kini_private.meals').fetchone()[0]==0


def test_unlinked_A_outflow_is_not_deducted_again(http,db,monkeypatch):
    from app.services.lg_kini_cooking_review import deduct_known_usage
    client,headers=http;cooking=seed_cooking(db,client,headers)
    original=db.execute
    def execute(sql,params=()):
        if 'pg_advisory_xact_lock' in sql:return original('SELECT 1')
        if 'apply_inventory_event' in sql:raise AssertionError('must not deduct existing A output')
        return original(sql,params)
    monkeypatch.setattr(db,'execute',execute)
    db.execute('INSERT INTO kini_private.inventory_events(id,account_id,event_type,status,items,applied_at) VALUES (?,?,?,?,?,CURRENT_TIMESTAMP)',
        (str(uuid4()),ACCOUNT,'stock_out','applied',json.dumps([{'ingredient_id':'ingredient:bean','quantity_g':100}])))
    events,pending=deduct_known_usage(Repository(db,ACCOUNT),cooking['id'],{'usage':[{'ingredient_id':'ingredient:bean','quantity_g':100}]},str(uuid4()))
    assert not events and pending[0]['reason']=='unlinked_A_stock_out_requires_reconciliation'


@pytest.mark.parametrize('unit, balance, expected', [('g', .3, .2), ('kg', .003, .0029)])
def test_decimal_inventory_balance_matches_postgres_json_constraint(http,db,monkeypatch,unit,balance,expected):
    from decimal import Decimal
    from app.services.lg_kini_cooking_review import deduct_known_usage
    client,headers=http;cooking=seed_cooking(db,client,headers)
    stock=str(uuid4());event=str(uuid4());original=db.execute
    db.execute('INSERT INTO kini_private.inventory_items(id,account_id,ingredient_id,name,quantity,unit) VALUES (?,?,?,?,?,?)',
        (stock,ACCOUNT,'ingredient:bean','콩',balance,unit))
    def execute(sql,params=()):
        if 'pg_advisory_xact_lock' in sql:return original('SELECT 1')
        if 'apply_inventory_event' in sql:
            line=json.loads(params[-1])[0]
            assert (line['unit'], line['after']) == (unit, expected)
            assert Decimal(str(line['after']))==Decimal(str(line['before']))+Decimal(str(line['delta']))
            return original('SELECT ? AS event_id',(event,))
        return original(sql,params)
    monkeypatch.setattr(db,'execute',execute)
    events,pending=deduct_known_usage(Repository(db,ACCOUNT),cooking['id'],
        {'usage':[{'ingredient_id':'ingredient:bean','quantity_g':.1}]},str(uuid4()))
    assert events==[event] and not pending


@pytest.mark.parametrize('expiry,balance', [('2000-01-01', 100), (None, 0), (None, -1)])
def test_auto_deduction_never_uses_expired_or_nonpositive_stock(http, db, monkeypatch, expiry, balance):
    from app.services.lg_kini_cooking_review import deduct_known_usage
    client, headers = http
    cooking = seed_cooking(db, client, headers)
    db.execute('INSERT INTO kini_private.inventory_items(id,account_id,ingredient_id,name,quantity,unit,expires_on) '
               'VALUES (?,?,?,?,?,?,?)', (str(uuid4()), ACCOUNT, 'ingredient:bean', '콩', balance, 'g', expiry))
    original = db.execute
    def execute(sql, params=()):
        if 'pg_advisory_xact_lock' in sql:
            return original('SELECT 1')
        if 'apply_inventory_event' in sql:
            raise AssertionError('unusable stock must remain unchanged')
        return original(sql, params)
    monkeypatch.setattr(db, 'execute', execute)
    events, pending = deduct_known_usage(Repository(db, ACCOUNT), cooking['id'],
        {'usage': [{'ingredient_id': 'ingredient:bean', 'quantity_g': 1}]}, str(uuid4()))
    assert not events and pending[0]['reason'] == 'usage_or_stock_quantity_unconfirmed'
