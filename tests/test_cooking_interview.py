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


def test_ingredient_edits_keep_original_diners(context):
    context['participants'].append({'id':10,'name':'둘째'})
    context['ingredients'].extend([{'ingredient_id':4,'name':'양파'}, {'ingredient_id':5,'name':'당근'}])
    replaced=next_turn(context,turn(context),'양파 대신 당근 50g 넣었어')
    capture=replaced['state']['capture']
    assert [(c['ingredient_id'],c['operation'],c['quantity']) for c in capture['changes']] == [
        (4,'exclude',None), (5,'set',50)]
    review=next_turn(context,replaced,action='complete')
    assert review['state']['capture']['participant_ids']==[9,10]
    assert '함께 먹는 가족' not in review['answer']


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
    assert '현재 레시피에서 확인할 수 있는 내용만' in answer['answer']
    followup = next_turn(context, answer, '그럼 포장 안에 물은 어떻게 해?')
    assert '현재 레시피에서 확인할 수 있는 내용만' in followup['answer']
    for result in (answer, followup):
        assert result['state']['capture'] == changed['state']['capture']
        assert result['effect'] == 'none' and result['persisted'] is False
        assert result['reason_code'] == 'question_not_grounded' and result['audio']['speak']


def test_help_after_change_uses_relevant_recipe_step_and_record(context):
    context['steps'] = ['물을 끓여 줘.', '물이 끓으면 설탕을 넣어 줘.']
    changed = next_turn(context, turn(context), '소금 2g 추가했어')
    for text, phrase in [('설탕은 언제 넣어', '변경 전 레시피 2단계'),
                         ('소금 얼마나 추가했지?', '추가 2g'),
                         ('국물이 너무 짜', '현재 레시피에서 확인할 수 있는 내용만'),
                         ('소스가 너무 묽은데?', '현재 레시피에서 확인할 수 있는 내용만')]:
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
    context['steps'] += ['약불로 줄여 줘.', '접시에 담아 줘.']
    request = DialogueRequest(request_id='heat', purpose='change_tracking', action='utterance',
                              state=review['state'], text='팬은 얼마나 뜨겁게 해야 해?')
    for selection in [0, -1, True, 2, 'made-up instruction']:
        result = advance(context, request, select_step=lambda *_: selection)
        if type(selection) is int and selection == 0:
            assert '변경 전' in result['answer'] and '중불' in result['answer']
        else:
            assert result['reason_code'] == 'question_not_grounded'
            assert 'made-up' not in result['answer']
        assert result['state']['capture'] == review['state']['capture']
        assert result['state']['conversation_context']['pending_question']['ingredient_id'] == 1


def test_recipe_amounts_and_natural_next_steps_are_read_only(context):
    context['ingredients'] += [
        {'ingredient_id': 4, 'name': '브로콜리', 'aliases': ['브로콜리']},
        {'ingredient_id': 5, 'name': '다진 마늘', 'aliases': ['다진 마늘']},
        {'ingredient_id': 6, 'name': '양파', 'aliases': ['양파']},
    ]
    context['base_ingredients'] = [
        {**context['ingredients'][3], 'quantity_g': 150.25},
        {**context['ingredients'][4], 'quantity_g': 15},
        {**context['ingredients'][5], 'quantity_g': None},
    ]
    context['planned_servings'] = 2
    context['steps'] = ['양파를 썰어 줘.', '다진 마늘을 볶아 줘.', '브로콜리와 양파를 넣어 줘.', '중불에서 3분간 볶아 줘.']
    changed = next_turn(context, turn(context), '소금 2g 추가했어')
    for question, phrase in [('브로콜리 몇 그램이었지', '150.25g'),
                             ('브로콜리 사용량', '150.25g'),
                             ('양파 몇 그램 넣어야 해?', '확인된 중량이 없어'),
                             ('설탕 몇 그램?', '현재 레시피에 없어'),
                             ('오늘 날씨 어때', '현재 레시피에서 확인할 수 있는 내용만')]:
        reply = next_turn(context, changed, question)
        assert phrase in reply['answer']
        assert reply['state']['capture'] == changed['state']['capture']
        assert reply['effect'] == 'none' and not reply['persisted']
    moved = next_turn(context, changed, '다진 마늘 다 볶았어. 그 다음에 뭐였지')
    assert moved['state']['step_index'] == 2 and '브로콜리와 양파를 넣어 줘' in moved['answer']
    assert moved['state']['capture'] == changed['state']['capture'] and moved['effect'] == 'none'
    ingredients_next = next_turn(context, changed, '다진 마늘 다 볶았어. 다음에 어떤 재료를 넣어야 해?')
    assert ingredients_next['state']['step_index'] == 2 and '브로콜리와 양파를 넣어 줘' in ingredients_next['answer']
    repeated = next_turn(context, moved, '다진 마늘 다 볶았어. 그 다음에 뭐였지?')
    assert repeated['state']['step_index'] == 2
    progress = next_turn(context, moved, '현재 단계 다 했어. 그 다음에는 뭐야?')
    assert progress['state']['step_index'] == 3
    last = next_turn(context, moved, '그 다음 스텝이 뭐지?')
    assert last['state']['step_index'] == 3 and '3분' in last['answer']
    ended = next_turn(context, last, '다음 단계')
    assert ended['state']['step_index'] == 3 and '마지막 단계' in ended['answer']
    assert ended['state']['capture']['phase'] == 'cooking' and ended['effect'] == 'none'
    ambiguous = next_turn(context, changed, '아직 다진 마늘 안 볶았어. 다음에 뭐야?')
    assert ambiguous['reason_code'] == 'question_not_grounded' and ambiguous['state']['step_index'] == 0
    clarified = next_turn(context, ambiguous, '2단계 끝냈어')
    assert clarified['state']['step_index'] == 2 and clarified['state']['capture'] == changed['state']['capture']
    mixed = next_turn(context, changed, '브로콜리 20g 더 넣었어. 다음 단계 뭐야?')
    assert mixed['reason_code'] == 'cooking_context_required' and '따로 말해 줘' in mixed['answer']
    assert mixed['state']['capture'] == changed['state']['capture'] and mixed['state']['step_index'] == 0


def test_recipe_question_does_not_select_unrelated_step_or_family_plan(context):
    context['steps'] = ['소금을 넣어 줘.', '물을 끓여 줘.']
    start = turn(context)
    request = DialogueRequest(request_id='unrelated', purpose='change_tracking', action='utterance',
                              state=start['state'], text='오늘 날씨는 어때?')
    def unexpected(*_):
        pytest.fail('Unrelated questions must not call the selector')
    assert advance(context, request, select_step=unexpected)['reason_code'] == 'question_not_grounded'
    context['family_steps_differ'] = True
    reply = next_turn(context, start, '다음 단계')
    assert reply['state']['step_index'] == 0 and '가족별 조리 순서가 달라' in reply['answer']


def test_qualitative_recipe_question_explains_observation_without_moving_step(context):
    context['steps'] = ['채소를 손질해 줘.', '채소에서 물이 자작하게 나올 때까지 볶아 줘.']
    started = turn(context)
    direct = DialogueRequest(request_id='direct-observation', purpose='change_tracking', action='utterance',
                             state=started['state'], text='자작하게 나오는 기준이 뭐야')
    quick = advance(context, direct, explain_step=lambda *_: pytest.fail('Reviewed criterion needs no generated paraphrase'))
    assert '팬을 살짝 기울였을 때' in quick['answer'] and '2단계' in quick['answer']
    assert quick['state']['capture'] == started['state']['capture']
    question = DialogueRequest(request_id='observation', purpose='change_tracking', action='utterance',
                               state=started['state'], text='자작하게 나오는 기준을 어떻게 확인하면 돼?')
    calls = []
    def explain(text, step, guide, style, previous):
        calls.append((text, step, guide, style, previous))
        return '팬을 기울였을 때 바닥에 수분이 얕게 모이는지 봐 줘. 채소 전체가 잠기지 않는 정도야.'
    result = advance(context, question, explain_step=explain)
    assert calls[0][1] == context['steps'][1] and '물에 잠기지 않는' in calls[0][2]
    assert '2단계' in result['answer'] and '팬을 기울였을 때' in result['answer']
    assert result['state']['step_index'] == 0 and result['state']['capture'] == started['state']['capture']
    assert result['effect'] == 'none' and not result['persisted']
    fallback = advance(context, question, explain_step=lambda *_: None)
    assert '팬을 살짝 기울였을 때' in fallback['answer'] and '재료의 종류와 양' in fallback['answer']
    assert fallback['state']['capture'] == started['state']['capture']

    followup = DialogueRequest(request_id='simplify', purpose='change_tracking', action='utterance',
                               state=result['state'], text='더 쉽게 주걱으로 확인하는 예를 들어 줘')
    def simplify(text, step, guide, style, previous):
        assert step == context['steps'][1] and style == 'example'
        assert previous['question'] == question.text and '팬을 기울였을 때' in previous['answer']
        return '국처럼 채소가 잠기는 게 아니라 팬 바닥에 물이 살짝 보이는 정도야.'
    simplified = advance(context, followup, explain_step=simplify)
    assert '국처럼' in simplified['answer'] and simplified['state']['step_index'] == 0
    assert simplified['state']['capture'] == started['state']['capture']
    misheard = DialogueRequest(request_id='misheard-example', purpose='change_tracking', action='utterance',
                                state=result['state'], text='더 쉽게 일을 들어져')
    repaired = advance(context, misheard, explain_step=lambda *_: None)
    assert repaired['state']['capture'] == started['state']['capture']
    assert '국처럼' in repaired['answer'] and repaired['effect'] == 'none'
    reason_request = DialogueRequest(request_id='reason', purpose='change_tracking', action='utterance',
                                     state=simplified['state'], text='왜 그렇게 해야 돼? 수분은 무슨 역할이야?')
    def reason(text, step, guide, style, previous):
        assert step == context['steps'][1] and style == 'reason' and '국처럼' in previous['answer']
        return '채소에서 나오는 수분으로 부드럽게 볶을 수 있는 상태를 확인하려는 거야.'
    why = advance(context, reason_request, explain_step=reason)
    assert '부드럽게 볶을 수' in why['answer'] and why['effect'] == 'none'
    reason_fallback = advance(context, reason_request, explain_step=lambda *_: None)
    assert '일반적인 조리 목적' in reason_fallback['answer'] and '바닥에 수분이 얕게 모인 상태' in reason_fallback['answer']
    direct_reason = DialogueRequest(request_id='direct-reason', purpose='change_tracking', action='utterance',
                                    state=simplified['state'], text='왜 그래야 돼?')
    quick_reason = advance(context, direct_reason, explain_step=lambda *_: pytest.fail('Reviewed reason needs no generation'))
    assert '수분이 얕게 모인 상태' in quick_reason['answer']

    for text in ['노릇하게의 기준이 뭐야?', '오늘 날씨 어때?', '채소가 상했어 먹어도 돼?']:
        request = DialogueRequest(request_id='out-of-scope', purpose='change_tracking', action='utterance',
                                  state=started['state'], text=text)
        reply = advance(context, request, explain_step=lambda *_: pytest.fail('Unrelated or safety question'))
        assert reply['reason_code'] in {'question_not_grounded', 'safety_confirmation_required'}
        assert reply['state']['capture'] == started['state']['capture']


def test_unlisted_recipe_expression_can_use_model_but_exact_heat_is_read(context):
    context['steps'] = ['중불에서 채소가 통통해질 때까지 볶아 줘.']
    started = turn(context)
    request = DialogueRequest(request_id='unlisted', purpose='change_tracking', action='utterance',
                              state=started['state'], text='통통해지는 기준이 뭐야?')
    reply = advance(context, request, explain_step=lambda *_: '채소 표면이 팽팽해져 부피가 달라지는 모습을 확인해 줘.')
    assert '표면이 팽팽해져' in reply['answer'] and reply['effect'] == 'none'
    heat = DialogueRequest(request_id='exact-heat', purpose='change_tracking', action='utterance',
                           state=started['state'], text='불 세기는 어느 정도야?')
    reply = advance(context, heat, explain_step=lambda *_: pytest.fail('Exact heat uses recipe lookup'))
    assert '중불' in reply['answer'] and reply['reason_code'] is None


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


def test_http_recipe_amount_uses_confirmed_batch_and_keeps_stored_draft(http, db):
    client, headers = http
    cooking = seed_cooking(db, client, headers)
    path = f"/api/cooking-sessions/{cooking['id']}/dialogue"
    before = db.execute('SELECT ingredients FROM kini_private.cooking_sessions WHERE id=?', (cooking['id'],)).fetchone()[0]
    started = client.post(path, headers=headers, json={
        'request_id': 'recipe-start', 'purpose': 'change_tracking', 'action': 'start'})
    assert started.status_code == 200
    response = client.post(path, headers=headers, json={
        'request_id': 'recipe-amount', 'purpose': 'change_tracking', 'action': 'utterance',
        'text': '콩 몇 그램이었지?', 'state': started.json['state']})
    assert response.status_code == 200
    assert f"{cooking['ingredients'][0]['quantity_g']:g}g" in response.json['answer']
    assert response.json['state']['capture'] == started.json['state']['capture']
    assert response.json['effect'] == 'none' and not response.json['persisted']
    assert db.execute('SELECT ingredients FROM kini_private.cooking_sessions WHERE id=?', (cooking['id'],)).fetchone()[0] == before


def test_recipe_questions_over_local_http_server(http, db, monkeypatch):
    """Real loopback HTTP through the authenticated production blueprint."""
    from concurrent.futures import ThreadPoolExecutor
    from werkzeug.serving import make_server
    import requests

    monkeypatch.setenv('KINI_COOKING_LOCAL_AI', '0')
    monkeypatch.setenv('KINI_B_AI_MODE', 'rules-only')
    client, _ = http
    steps = ['콩을 씻어 줘.', '콩을 중불에서 물기가 자작하게 될 때까지 볶아 줘.', '접시에 담아 줘.']
    db.execute('UPDATE public.recipes SET cooking=? WHERE id=?',
               (json.dumps({'조리단계': [{'설명': step} for step in steps]}), 'recipe:beans'))
    db.connection.commit()

    # The in-memory SQLite fixture belongs to the test thread. Serve each real
    # loopback request on that thread while the HTTP client runs in a worker.
    with make_server('127.0.0.1', 0, client.application) as server, ThreadPoolExecutor(max_workers=1) as worker:
        server.timeout = 10
        def send(method, path, payload, headers=None):
            def fetch():
                with requests.Session() as session:
                    session.trust_env = False
                    return session.request(method, f'http://127.0.0.1:{server.server_port}{path}',
                                           json=payload, headers=headers, timeout=10)
            pending = worker.submit(fetch)
            server.handle_request()
            return pending.result(timeout=10)

        login = send('POST', '/api/auth/login', {'login_name': 'synthetic', 'password': 'synthetic-password'})
        assert login.status_code == 200
        headers = {'Authorization': 'Bearer ' + login.json()['access_token']}
        recommendation = send('POST', '/api/recommendations', request_conditions(), headers)
        assert recommendation.status_code == 201
        cooking = send('POST', '/api/cooking-sessions', {
            'recommendation_request_id': recommendation.json()['request_id'],
            'recipe_id': 'recipe:beans', 'confirmed': True}, headers)
        assert cooking.status_code == 201
        cooking = cooking.json()
        path = f"/api/cooking-sessions/{cooking['id']}/dialogue"
        before = db.execute('SELECT ingredients FROM kini_private.cooking_sessions WHERE id=?', (cooking['id'],)).fetchone()[0]
        payload = {'request_id': 'local-start', 'purpose': 'change_tracking', 'action': 'start'}
        assert send('POST', path, payload).status_code == 401
        response = send('POST', path, payload, headers)
        assert response.status_code == 200
        state = response.json()['state']
        capture = state['capture']
        for number, (utterance, expected, index) in enumerate([
            ('콩 몇 그램이었지', f"{cooking['ingredients'][0]['quantity_g']:g}g", 0),
            ('콩 다 씻었어. 다음 단계 뭐야?', steps[1], 1),
            ('자작하게 나오는 기준이 뭐야?', '재료 전체가 물에 잠기지 않는 정도', 1),
            ('더 쉽게 일을 들어져', '국처럼 물에 잠긴 모습보다 물기가 적어', 1),
            ('왜 그렇게 해야 돼?', '바닥에 수분이 얕게 모인 상태', 1),
            ('그 다음 스텝이 뭐지?', steps[2], 2),
            ('오늘 날씨 어때', '현재 레시피에서 확인할 수 있는 내용만', 2),
        ]):
            response = send('POST', path, {'request_id': f'local-{number}', 'purpose': 'change_tracking',
                            'action': 'utterance', 'text': utterance, 'state': state}, headers)
            assert response.status_code == 200
            result = response.json()
            assert expected in result['answer']
            assert result['state']['step_index'] == index and result['state']['capture'] == capture
            assert result['effect'] == 'none' and result['persisted'] is False
            state = result['state']
        response = send('POST', path, {'request_id': 'local-change', 'purpose': 'change_tracking',
                        'action': 'utterance', 'text': '콩 20g 더 넣었어', 'state': state}, headers).json()
        assert response['effect'] == 'draft_updated' and response['state']['capture']['changes'][0]['quantity'] == 20
        response = send('POST', path, {'request_id': 'local-complete', 'purpose': 'change_tracking',
                        'action': 'complete', 'state': response['state']}, headers).json()
        assert response['effect'] == 'review_usage' and response['state']['capture']['phase'] == 'review'
        assert db.execute('SELECT ingredients FROM kini_private.cooking_sessions WHERE id=?', (cooking['id'],)).fetchone()[0] == before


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
        "SELECT id,name FROM public.ingredients WHERE id IN ('ingredient:bean')",
    ]
    assert completed.json['state']['capture']['phase'] == 'review'
    assert completed.json['state']['capture']['participant_ids'] == [PERSON]
    assert completed.json['state']['context_version'] == state['context_version']
    assert completed.json['effect'] == 'review_usage'
    assert '조리 기록 저장' in completed.json['answer']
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


@pytest.mark.parametrize("compact", [False, True])
@pytest.mark.parametrize("shares", [(30,50), (50,0)])
def test_deferred_intake_shares_use_whole_batch_and_single_stock_event(http, db, monkeypatch, compact, shares):
    client, headers = http
    other = str(uuid4())
    db.execute('INSERT INTO kini_private.members(id,account_id,name,age,profile) VALUES (?,?,?,?,?)',
               (other,ACCOUNT,'아빠',35,json.dumps({'habitual_servings':.5})))
    db.connection.commit()
    suggested = client.post('/api/recommendations', headers=headers,
                            json=request_conditions(participant_ids=[PERSON,other])).json
    created = client.post('/api/cooking-sessions', headers=headers, json={'confirmed':True,
        'recommendation_request_id':suggested['request_id'], 'recipe_id':suggested['recommendations'][0]['recipe_id']}).json
    path = '/api/cooking-sessions/' + created['id']
    if compact:
        db.execute("ALTER TABLE kini_private.cooking_sessions ADD COLUMN review TEXT DEFAULT '{}'")
        monkeypatch.setenv('KINI_PRIVATE_STORAGE_VERSION','compact_v2')
        monkeypatch.setenv('KINI_COOKING_LINE_IDS','short_v1')
    db.execute('CREATE TABLE public.ingredient_conversions(ingredient_id TEXT, basis_quantity REAL, grams REAL, unit_name TEXT, source_payload TEXT)')
    db.execute("INSERT INTO public.ingredient_conversions VALUES ('ingredient:bean',1,100,'개',NULL)")
    stock = str(uuid4())
    db.execute('INSERT INTO kini_private.inventory_items(id,account_id,ingredient_id,name,quantity,unit) VALUES (?,?,?,?,?,?)',
               (stock,ACCOUNT,'ingredient:bean','콩',5,'개'))
    db.connection.commit()  # Keep setup independent of the rejected review's rollback.
    journal = []
    execute = db.execute
    def intercept(sql,params=()):
        if 'pg_advisory_xact_lock' in sql:
            return execute('SELECT 1')
        if 'apply_inventory_event' in sql:
            journal.extend(json.loads(params[-1]))
            return execute('SELECT ? AS event_id',(str(uuid4()),))
        return execute(sql,params)
    monkeypatch.setattr(db,'execute',intercept)
    state = client.post(path+'/dialogue',headers=headers,json={
        'request_id':'start','purpose':'change_tracking','action':'start'}).json['state']
    body = {'confirmed':True,'request_id':str(uuid4()),'context_version':state['context_version'],
            'defer_intake':True,'capture':{'phase':'review','participant_ids':[PERSON,other],
                'changes':[{'ingredient_id':'ingredient:bean','operation':'set','quantity':2,'unit':'개'}]}}
    report = '/api/reports/nutrition?include_history=1&include_pending=1&period=week'
    assert client.get(report,headers=headers).json['pending_cooking']==[]
    removed = deepcopy(body)
    removed['capture']['participant_ids'] = [PERSON]
    rejected = client.post(path+'/review',headers=headers,json=removed)
    assert rejected.status_code == 400 and rejected.json['code'] == 'cooking_participants_changed'
    assert not journal
    saved = client.post(path+'/review',headers=headers,json=body)
    assert saved.status_code==200, saved.json
    assert client.post(path+'/review',headers=headers,json=body).json['replayed']
    assert [(l['before'],l['after'],l['unit']) for l in journal]==[(5,3,'개')]
    pending = client.get(report,headers=headers).json
    assert pending['history']['total']==0 and len(pending['pending_cooking'])==1
    batch = pending['pending_cooking'][0]
    assert batch['session_id']==created['id'] and batch['meal_slot']=='dinner'
    assert [p['member_id'] for p in batch['members']] == [PERSON,other]
    changed, = batch['changes']
    facts = changed.pop('input_facts')
    assert changed == {'name':'콩','operation':'set','quantity':2,'unit':'개',
                       'replaces':None,'member_id':None}
    assert facts['input_g'] == 200 and facts['grams_per_unit'] == 100
    assert facts['nutrition']['energy_kcal'] == 200
    assert 'request_key' not in str(batch)
    assert client.get(report+'&household_id='+OTHER,headers=headers).status_code==403
    meal = {'confirmed':True,'request_id':str(uuid4())}
    assert batch['meal_slot'] == 'dinner'
    if compact:  # Older clients may echo the same saved date and meal.
        meal.update(meal_slot='dinner', eaten_at=batch['cooked_on']+'T12:00:00+09:00')
    valid_shares = [{'member_id':PERSON,'percent':30},{'member_id':other,'percent':50}]
    for override in ({'meal_slot':'lunch'}, {'eaten_at':'2000-01-01T12:00:00+09:00'}):
        rejected = client.post(path+'/eat',headers=headers,json={**meal, 'percentages':valid_shares, **override})
        assert rejected.status_code == 400 and rejected.json['code'] == 'intake_schedule_locked'
    def record(first,second,mid=other):
        return client.post(path+'/eat',headers=headers,json={**meal,'percentages':[
            {'member_id':PERSON,'percent':first},{'member_id':mid,'percent':second}]})
    for a,b in [(0,0),(60,50),(-1,50),(True,50),(50.5,40)]:
        assert record(a,b).status_code==400
    assert record(30,50,PERSON).status_code==400
    assert record(30,50,OTHER).status_code==400
    assert client.post(path+'/eat',headers=headers,json=meal).status_code==400
    assert db.execute('SELECT COUNT(*) FROM kini_private.meals').fetchone()[0]==0
    # Original profile weights were 2:1. A non-diner stays in the batch but has no meal.
    assert record(*shares).status_code==201
    assert record(*shares).json['replayed']
    assert record(50,30).status_code==400
    assert len(journal)==1
    meals = db.execute('SELECT member_id,meal_date,meal_slot,items FROM kini_private.meals').fetchall()
    expected = {mid:pct/100 for mid,pct in zip((PERSON,other), shares) if pct}
    assert len(meals)==len(expected)
    for row in meals:
        item = json.loads(row['items'])[0]
        share = expected[row['member_id']]
        assert str(row['meal_date']) == batch['cooked_on'] and row['meal_slot'] == 'dinner'
        assert item['ingredients'][0]['consumed_quantity']==pytest.approx(200*share)
        for nutrient, total in [('energy_kcal',400),('protein_g',40),('carbohydrate_g',40),('sodium_mg',100)]:
            assert item['nutrition'][nutrient]['amount']==pytest.approx(total*share)
    assert client.get(path,headers=headers).json['cooking_review']['leftover_ratio']==(100-sum(shares))/100
    summary = client.get(report,headers=headers).json
    assert summary['pending_cooking']==[] and summary['nutrition_totals']['energy_kcal']==400*sum(shares)/100


def test_ingredient_estimates_do_not_fill_gaps_from_dish_medians(db):
    from app.services.lg_kini_cooking import ingredient_based_recipes
    repo = Repository(db, ACCOUNT)
    original, = repo.recipes()
    estimated = {**original, 'nutrition_status':'estimated',
                 'nutrition':dict.fromkeys(original['nutrition'], 999)}
    catalog = repo.ingredients(include_images=False)
    first, untouched = ingredient_based_recipes([estimated, original], catalog)
    assert first['nutrition']['energy_kcal'] == 100
    assert first['nutrition']['sodium_mg'] == 0
    assert first['nutrition']['sugar_g'] is None
    assert untouched == original and estimated['nutrition']['energy_kcal'] == 999
    for missing in ({'ingredient_id':None}, {'quantity_g':None}, {'mapping_status':'연결 확인 필요'}):
        incomplete = {**estimated, 'ingredients':[*estimated['ingredients'],
                      {**estimated['ingredients'][0], **missing}]}
        checked, = ingredient_based_recipes([incomplete], catalog)
        assert all(v is None for v in checked['nutrition'].values())
    catalog['ingredient:bean']['nutrition'] = {'기준단위':'ml', '기준량':100, '열량_kcal':100}
    checked, = ingredient_based_recipes([estimated], catalog)
    assert all(v is None for v in checked['nutrition'].values())


@pytest.mark.parametrize('add_grams,percent', [(0, 100), (20, 50)])
def test_estimated_menu_uses_same_grams_through_intake(http, db, monkeypatch, add_grams, percent):
    from app.services import lg_kini_cooking_review as service
    from app.services.recommendation_storage import candidates_for_storage, hydrate_candidates
    from app.services.lg_kini_repository import meal_nutrition
    client, headers = http
    monkeypatch.setenv('KINI_RECIPE_SOURCE', '10000recipe')
    monkeypatch.delenv('KINI_DEMO_RECIPE_IDS', raising=False)
    db.execute("UPDATE sources.active_data_releases SET source_code='10000recipe'")
    db.execute("UPDATE sources.registry SET code='10000recipe'")
    db.execute("UPDATE sources.releases SET source_code='10000recipe'")
    rid = '10000recipe:100001'
    # The stored estimate is 200 kcal/serving. The actual recipe has two
    # lines of the same ingredient totalling 200 g for two servings.
    lines = [{'식자재ID':'ingredient:bean', '이름':'콩', '중량_g':grams, '연결상태':'이름 일치'}
             for grams in (120, 80)]
    db.execute("""UPDATE public.recipes SET id=?,ingredients=?,
                  cooking=json_set(cooking,'$.영양추정.status','estimated')""", (rid, json.dumps(lines)))
    db.execute("""UPDATE public.ingredients SET nutrition=json_set(nutrition,'$.당류_g',3)""")
    db.connection.commit()
    expected = dict(energy_kcal=100, protein_g=10, carbohydrate_g=10, fat_g=2, sodium_mg=0, sugar_g=3, fiber_g=5)
    url = '/api/data/catalog/recipes'
    assert client.get(url, headers=headers).json['items'][0]['nutrition'] == expected
    detail = client.get(url+'/'+rid, headers=headers).json['item']['nutrition']
    assert {k:v['amount'] for k,v in detail.items()} == expected
    assert all(v['basis_unit']=='serving' and v['basis_amount']==1 for v in detail.values())
    result = client.post('/api/recommendations', headers=headers, json=request_conditions()).json
    candidate, = result['recommendations']
    assert candidate['nutrition_per_serving'] == expected
    stored, warnings = candidates_for_storage([candidate], result['warnings'])
    restored, = hydrate_candidates(Repository(db, ACCOUNT), stored, warnings, request_conditions())
    assert restored['nutrition_per_serving'] == expected
    route = '/api/recommendations/'+result['request_id']+'/preparation'
    form = client.post(route, headers=headers, json={'recipe_id':rid}).json['preparation']
    confirmation = {'snapshot':form['snapshot'], 'recipe_servings':1, 'planned_servings':1, 'confirmed':True,
                    'lines':[{'line_index':i, 'ingredient_id':'ingredient:bean', 'quantity_g':grams}
                             for i,grams in enumerate((60,40))]}
    created = client.post('/api/cooking-sessions', headers=headers, json={'confirmed':True,
        'recommendation_request_id':result['request_id'], 'recipe_id':rid, 'preparation':confirmation})
    assert created.status_code == 201, created.json
    assert created.json['nutrition_per_serving'] == expected
    path = '/api/cooking-sessions/'+created.json['id']
    state = client.post(path+'/dialogue', headers=headers, json={
        'request_id':'start','purpose':'change_tracking','action':'start'}).json['state']
    changes = [{'ingredient_id':'ingredient:bean','operation':'add','quantity':add_grams,'unit':'g'}] if add_grams else []
    monkeypatch.setattr(service,'deduct_known_usage',lambda *args,**kwargs: ([],[]))
    saved = client.post(path+'/review', headers=headers, json={
        'request_id':str(uuid4()), 'confirmed':True, 'defer_intake':True,
        'context_version':state['context_version'], 'capture':{**state['capture'], 'phase':'review','changes':changes}})
    assert saved.status_code == 200, saved.json
    total = {k:v*(100+add_grams)/100 for k,v in expected.items()}
    assert saved.json['review']['portions'][0]['nutrition'] == pytest.approx(total)
    eaten = client.post(path+'/eat', headers=headers, json={'request_id':str(uuid4()), 'confirmed':True,
        'percentages':[{'member_id':PERSON,'percent':percent}]})
    assert eaten.status_code == 201, eaten.json
    items = json.loads(db.execute('SELECT items FROM kini_private.meals').fetchone()[0])
    assert meal_nutrition(items) == pytest.approx({k:v*percent/100 for k,v in total.items()})


@pytest.mark.parametrize('compact', [False, True])
def test_deferred_dishes_share_a_meal_and_replay_per_cooking_session(http, db, monkeypatch, compact):
    from app.services import lg_kini_cooking_review as service
    from app.services.lg_kini_repository import meal_snapshot
    from app.services.meal_storage import items_json
    from app.services.private_nonces import server_key
    client, headers = http
    second = str(uuid4())
    db.execute('INSERT INTO kini_private.members(id,account_id,name,age,profile) VALUES (?,?,?,?,?)',
               (second, ACCOUNT, '아빠', 35, json.dumps({'habitual_servings': 1})))
    db.connection.commit()
    paths = []
    for participants in ([PERSON, second], [PERSON]):
        rec = client.post('/api/recommendations', headers=headers,
                          json=request_conditions(participant_ids=participants)).json
        created = client.post('/api/cooking-sessions', headers=headers, json={'confirmed': True,
            'recommendation_request_id':rec['request_id'], 'recipe_id':rec['recommendations'][0]['recipe_id']})
        assert created.status_code == 201, created.json
        paths.append('/api/cooking-sessions/' + created.json['id'])
    if compact:
        db.execute("ALTER TABLE kini_private.cooking_sessions ADD COLUMN review TEXT DEFAULT '{}'")
        monkeypatch.setenv('KINI_PRIVATE_STORAGE_VERSION', 'compact_v2')
        monkeypatch.setenv('KINI_COOKING_LINE_IDS', 'short_v1')
        monkeypatch.setenv('KINI_SERVER_NONCES', 'n23_v1')
    stock_calls = []
    monkeypatch.setattr(service, 'deduct_known_usage', lambda *a, **kw: (stock_calls.append(1) or ([], [])))
    for path in paths:
        state = client.post(path+'/dialogue', headers=headers, json={
            'request_id':'start', 'purpose':'change_tracking', 'action':'start'}).json['state']
        saved = client.post(path+'/review', headers=headers, json={
            'request_id':str(uuid4()), 'confirmed':True, 'defer_intake':True,
            'context_version':state['context_version'], 'capture':{**state['capture'], 'phase':'review'}})
        assert saved.status_code == 200, saved.json
    report = '/api/reports/nutrition?include_history=1&include_pending=1&period=week'
    pending = client.get(report, headers=headers).json['pending_cooking']
    assert len(pending) == 2
    day = pending[0]['cooked_on']
    direct = meal_snapshot(str(uuid4()), '밥', 1, 'servings', {'energy_kcal': 150}, basis={'source':'test'})
    original = items_json([direct])
    feedback = json.dumps({'taste':'good'})
    for slot in ('dinner', 'lunch'):
        db.execute("""INSERT INTO kini_private.meals(account_id,member_id,meal_date,meal_slot,status,
            items,feedback,save_request_key,payload_hash) VALUES (?,?,?,?,'confirmed',?,?,?,?)""",
            (ACCOUNT, PERSON, day, slot, original, feedback, server_key(str(uuid4())), 'b'*64))
    db.connection.commit()
    def dinner():
        return db.execute("SELECT * FROM kini_private.meals WHERE member_id=? AND meal_slot='dinner'", (PERSON,)).fetchone()
    initial = dinner()
    first = {'confirmed':True,'request_id':str(uuid4()),'percentages':[
        {'member_id':PERSON,'percent':30},{'member_id':second,'percent':50}]}
    extra = {'confirmed':True,'request_id':str(uuid4()),'percentages':[{'member_id':PERSON,'percent':100}]}
    def eat(index, payload):
        return client.post(paths[index]+'/eat', headers=headers, json=payload)
    # A second diner's unfinished draft must roll back the first diner's append.
    db.execute("""INSERT INTO kini_private.meals(account_id,member_id,meal_date,meal_slot,status,items)
                  VALUES (?,?,?,'dinner','draft','[]')""", (ACCOUNT, second, day))
    db.connection.commit()
    blocked = eat(0, first)
    assert blocked.status_code == 409 and blocked.json['code'] == 'meal_draft_conflict'
    assert dinner()['items'] == original and dinner()['revision'] == initial['revision']
    assert len(client.get(report, headers=headers).json['pending_cooking']) == 2
    db.execute("DELETE FROM kini_private.meals WHERE member_id=? AND status='draft'", (second,))
    db.connection.commit()
    one = eat(0, first)
    assert one.status_code == 201 and initial['id'] in one.json['record_ids'], one.json
    assert eat(1, {**extra,'request_id':first['request_id']}).status_code == 409
    two = eat(1, extra)
    assert two.status_code == 201 and two.json['record_ids'] == [initial['id']], two.json
    for i, body, original_result in [(0, first, one), (1, extra, two)]:
        replay = eat(i, body)
        assert replay.json['replayed'] and replay.json['record_ids'] == original_result.json['record_ids']
        assert eat(i, {**body,'request_id':str(uuid4())}).status_code == 400
    changed = deepcopy(first)
    changed['percentages'][0]['percent'] = 20
    assert eat(0, changed).status_code == 400
    row = dinner()
    assert row['revision'] == initial['revision'] + 2 and row['feedback'] == feedback
    foods = json.loads(row['items'])
    assert len(foods) == 3 and foods[0] == json.loads(original)[0]
    assert [item['cooking_session_id'] for item in foods[1:]] == [p.split('/')[-1] for p in paths]
    assert len(stock_calls) == 2
    after = client.get(report, headers=headers).json
    assert not after['pending_cooking'] and after['history']['total'] == 3
    combined = next(record for record in after['history']['records'] if record['record_id'] == initial['id'])
    assert combined['recipe_name'] == ', '.join(food['name'] for food in foods)
    assert combined['nutrition_totals']['energy_kcal'] == pytest.approx(470)
    assert combined['nutrition_totals']['protein_g'] == pytest.approx(32)
    assert combined['items'][0]['nutrition']['protein_g'] is None
    people = {p['member_id']:p for p in after['members']}
    assert people[PERSON]['meal_comparison']['meal_count'] == 2  # lunch + one dinner
    assert people[PERSON]['meal_comparison']['nutrient_meal_counts']['protein_g'] == 1
    assert people[second]['meal_comparison']['meal_count'] == 1
    assert people[PERSON]['nutrition_totals']['energy_kcal'] == pytest.approx(150 + 150 + 120 + 200)
    assert people[second]['nutrition_totals']['energy_kcal'] == pytest.approx(200)
    assert db.execute("SELECT items FROM kini_private.meals WHERE meal_slot='lunch'").fetchone()[0] == original


def test_cooking_counts_and_mass_use_one_scoped_query_and_same_nutrition(http, db):
    client, headers = http
    draft = seed_cooking(db, client, headers)
    db.execute('CREATE TABLE public.ingredient_conversions(ingredient_id TEXT, basis_quantity REAL, grams REAL, unit_name TEXT, source_payload TEXT)')
    for key, name, kcal in [('egg','달걀',140), ('onion','양파',29), ('sausage','소시지',241)]:
        db.execute("INSERT INTO public.ingredients VALUES (?,?,?,?,'{}','refrigerated')",
                   (key,name,'food',json.dumps({'기준량':100,'기준단위':'g','열량_kcal':kcal,
                       '단백질_g':10,'탄수화물_g':5,'지방_g':2,'나트륨_mg':50})))
    rule = {'unit_rules':{'개':{'source_payload':{},'basis_quantity':2,'grams':100}}}
    db.execute("INSERT INTO public.ingredient_conversions VALUES ('egg',1,1,'g',?)", (json.dumps(rule),))
    db.execute("INSERT INTO public.ingredient_conversions VALUES ('onion',1,110,'개',NULL)")
    def review(inputs):
        changes = [Change(ingredient_id=key, quantity=amount, unit=unit, operation='add')
                   for key, amount, unit in inputs]
        capture = Capture(phase='review', participant_ids=[PERSON], changes=changes)
        return materialize(Repository(db,ACCOUNT), draft, capture, defer_intake=True)
    queries = []
    db.connection.set_trace_callback(queries.append)
    try:
        counts = review([('egg',2,'알'),('onion',.5,'개'),('sausage',2,'개')])
    finally:
        db.connection.set_trace_callback(None)
    reads = [q for q in queries if 'FROM public.ingredients' in q and 'nutrition' in q]
    assert len(reads) == 1 and 'JOIN public.ingredient_conversions' in reads[0] and 'WHERE i.id IN' in reads[0]
    mass = review([('egg',100,'g'),('onion',.055,'kg'),('sausage',76,'g')])
    actual = counts['portions'][0]['nutrition']
    assert actual == mass['portions'][0]['nutrition']
    assert actual['energy_kcal'] == pytest.approx(200 + 140 + .55*29 + .76*241)
    assert actual['protein_g'] == pytest.approx(20 + 2.31*10)
    assert [f['input_g'] for f in counts['change_facts']] == [100,55,76]
    assert counts['change_facts'][2]['nutrition']['energy_kcal'] == pytest.approx(183.16)
    assert counts['change_facts'][2]['reference_name'] == '프랑크소시지'
    assert all(not line['inventory_exact'] for line in counts['usage'] if line['ingredient_id'] in {'egg','onion','sausage'})
    # A unit-specific rule supersedes the reference. A conflict never falls back to an example.
    db.execute("INSERT INTO public.ingredient_conversions VALUES ('sausage',1,30,'개',NULL)")
    assert review([('sausage',2,'개')])['change_facts'][0]['input_g'] == 60
    db.execute("INSERT INTO public.ingredient_conversions VALUES ('sausage',1,60,'개',NULL)")
    assert review([('sausage',2,'개')])['change_facts'] == [{}]
    assert review([('sausage',2,'팩')])['change_facts'] == [{}]
    assert review([('sausage',100,'ml')])['change_facts'] == [{}]
    assert review([('sausage',50,'g')])['change_facts'][0]['input_g'] == 50


@pytest.mark.parametrize('legacy', [False, True])
def test_added_sausage_in_pending_batch_then_half_eaten(http, db, monkeypatch, legacy):
    from app.services.lg_kini_cooking_review import KEY
    from app.services.pre_cooking_substitutions import META, fingerprint
    from app.services.cooking_storage import update_ingredients
    client, headers = http
    draft = seed_cooking(db, client, headers)
    db.execute("ALTER TABLE kini_private.cooking_sessions ADD COLUMN review TEXT DEFAULT '{}'")
    monkeypatch.setenv('KINI_PRIVATE_STORAGE_VERSION','compact_v2')
    monkeypatch.setenv('KINI_COOKING_LINE_IDS','short_v1')
    db.execute('CREATE TABLE public.ingredient_conversions(ingredient_id TEXT, basis_quantity REAL, grams REAL, unit_name TEXT, source_payload TEXT)')
    db.execute("INSERT INTO public.ingredients VALUES ('sausage','소시지','meat',?,'{}','refrigerated')",
               (json.dumps({'기준량':100,'기준단위':'g','열량_kcal':241,'단백질_g':14.41}),))
    repo = Repository(db,ACCOUNT)
    lines = draft['ingredients']
    base = [{k: line[k] for k in ('ingredient_id','name','quantity_g')} for line in lines]
    lines[0][META] = {'steps':['조리'], 'ingredients_hash':fingerprint(base),
                      'planned_servings':draft['planned_servings'],
                      'nutrition_per_serving':{'energy_kcal':200,'protein_g':20}}
    capture = Capture(phase='review',participant_ids=[PERSON],
                      changes=[Change(ingredient_id='sausage',quantity=2,unit='개')])
    review = materialize(repo,draft,capture,defer_intake=True)
    review.update(request_key=str(uuid4()),payload_hash='a'*64)
    if legacy:
        del review['change_facts']
        portion, = review['portions']
        portion['nutrition'] = dict.fromkeys(portion['nutrition'])
        for line in [*portion['ingredients'],*review['usage']]:
            if line['ingredient_id']=='sausage':
                line['quantity_g']=None
                line['conversion_source']='ingredient_reference_or_unknown'
    else:
        # New batches must use their frozen values even after a catalog change.
        db.execute("UPDATE public.ingredients SET nutrition='{}' WHERE id='sausage'")
    lines[0][KEY] = review
    update_ingredients(repo,draft['id'],lines)
    db.connection.commit()
    queries = []
    db.connection.set_trace_callback(queries.append)
    try:
        report = client.get('/api/reports/nutrition?include_history=1&include_pending=1&period=week',headers=headers)
    finally:
        db.connection.set_trace_callback(None)
    assert sum('JOIN public.ingredient_conversions' in q for q in queries) == int(legacy)
    assert not any('UPDATE kini_private.cooking_sessions' in q for q in queries)
    pending, = report.json['pending_cooking']
    added, = pending['changes']
    assert not pending['energy_unavailable'] and added['is_new']
    assert added['input_facts']['input_g'] == 76
    assert added['input_facts']['nutrition']['energy_kcal'] == pytest.approx(183.16)
    body = {'confirmed':True,'request_id':str(uuid4()),'percentages':[{'member_id':PERSON,'percent':50}]}
    response = client.post('/api/cooking-sessions/'+draft['id']+'/eat',headers=headers,json=body)
    assert response.status_code==201, response.json
    meal = json.loads(db.execute('SELECT items FROM kini_private.meals').fetchone()[0])[0]
    assert meal['nutrition']['energy_kcal']['amount'] == pytest.approx((200*draft['planned_servings'] + 183.16)/2, abs=.01)
    sausage, = [i for i in meal['ingredients'] if i['ingredient_id']=='sausage']
    assert sausage['consumed_quantity'] == pytest.approx(38)
    assert db.execute('SELECT count(*) FROM kini_private.inventory_events').fetchone()[0] == 0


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


def test_package_deductions_use_original_balance_fifo_and_exact_journal(http, db, monkeypatch):
    from decimal import Decimal
    from app.services.lg_kini_cooking_review import deduct_known_usage

    client, headers = http
    session_id = seed_cooking(db, client, headers)['id']
    repo = Repository(db, ACCOUNT)
    db.execute('CREATE TABLE public.ingredient_conversions(ingredient_id TEXT, basis_quantity REAL, grams REAL, unit_name TEXT, source_payload TEXT)')
    db.execute("INSERT INTO public.ingredient_conversions VALUES ('citrus',1,88,'개',NULL)")
    db.execute("INSERT INTO public.ingredient_conversions VALUES ('bacon',1,15,'장',NULL)")
    for n, (key, name, unit, grams) in enumerate([
        ('tofu', '두부', '팩', None), ('tofu', '두부', '팩', 400),
        ('bacon', '베이컨', '개', None), ('citrus', '귤', '개', None),
    ], 1):
        info = {'status':'unknown'}
        if grams:
            info['package_capacity'] = {'amount': grams, 'unit':'g', 'per_unit':unit,
                                        'source':'package_label', 'confirmed':True}
        db.execute('''INSERT INTO kini_private.inventory_items
            (id,account_id,ingredient_id,name,quantity,unit,weight_info,received_at)
            VALUES (?,?,?,?,1,?,?,?)''', (f'I{n:06}', ACCOUNT, key, name, unit, json.dumps(info), f'2026-12-0{n}'))
    original = db.execute
    def execute(sql, params=()):
        if 'apply_inventory_event' not in sql:
            return original(sql, params)
        for row in json.loads(params[-1], parse_float=Decimal, parse_int=Decimal):
            assert row['before'] + row['delta'] == row['after']
            assert row['delta'] < 0 and row['after'] >= 0
            original('UPDATE kini_private.inventory_items SET quantity=? WHERE id=?',
                     (float(row['after']), row['inventory_item_id']))
        return original('SELECT ? AS event_id', (str(uuid4()),))
    monkeypatch.setattr(db, 'execute', execute)

    def use(key, grams, **options):
        return deduct_known_usage(repo, session_id, {'usage':[{'ingredient_id':key, 'quantity_g':grams}]},
                                  str(uuid4()), **options)
    def amounts():
        return [(x['quantity'], x['quantity_g']) for x in repo.inventory()]

    assert amounts() == [(1,300), (1,400), (1,None), (1,88)]
    assert not use('tofu', 100)[1]
    assert amounts()[0] == pytest.approx((2/3, 200))
    assert not use('tofu', 100)[1]
    assert amounts()[0] == pytest.approx((1/3, 100))
    assert not use('tofu', 260)[1]
    assert amounts()[0] == pytest.approx((.6, 240))
    assert not use('citrus', 26.4)[1]
    assert amounts()[-1] == pytest.approx((.7, 61.6))
    before = amounts()
    assert use('bacon', 10)[1] and use('tofu', 250)[1] and amounts() == before
    assert not use('bacon', None, counts={'bacon':(.5, '개')})[1]
    assert amounts()[1] == (.5, None)
    assert not use('tofu', 240)[1] and len(amounts()) == 2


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
