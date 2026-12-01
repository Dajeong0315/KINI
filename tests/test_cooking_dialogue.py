"""Policy and authorization tests; no model download or paid AI calls."""
from contextlib import closing
from copy import deepcopy
import json

import pytest

from app.services.cooking_dialogue import DialogueRequest, StaleDialogue, advance
from app.services.recommendation_repository import open_db
from test_b_runtime import store, login, payload


@pytest.fixture
def context():
    return {'session_id': 17, 'version': 'a' * 64,
            'ingredients': [{'ingredient_id': 1, 'name': '두부', 'aliases': ['두부']},
                            {'ingredient_id': 2, 'name': '버섯', 'aliases': ['버섯']}],
            'blocked_ids': [], 'steps': ['두부를 썹니다.', '버섯을 넣습니다. 충분히 익힙니다.'],
            'source': {'source': 'synthetic', 'release_id': 'synthetic-release'},
            'instructions_status': 'linked', 'recipe_changed': False}


def turn(context, action, state=None, text='', selector=None):
    return advance(context, DialogueRequest.model_validate(dict(
        request_id='turn-1', action=action, text=text, state=state)), select_step=selector)


def test_steps_interrupt_silence_pause_resume_and_end(context):
    start = turn(context, 'start')
    assert start['sources'][0]['step_index'] == 0
    next_step = turn(context, 'utterance', start['state'], '다음 단계')
    assert next_step['state']['step_index'] == 1
    for action in ('interrupt', 'silence'):
        result = turn(context, action, next_step['state'])
        assert result['state'] == next_step['state'] and result['answer'] == ''
        assert result['audio']['listen'] and not result['audio']['speak']
    paused = turn(context, 'utterance', next_step['state'], '일시정지')
    ignored = turn(context, 'utterance', paused['state'], '두부 반 모만 쓸게')
    assert ignored['state'] == paused['state'] and not ignored['answer']
    resumed = turn(context, 'utterance', ignored['state'], '다시 시작')
    assert resumed['state']['mode'] == 'listening' and resumed['state']['step_index'] == 1
    ended = turn(context, 'end', resumed['state'])
    assert not ended['audio']['listen']
    ignored = turn(context, 'utterance', ended['state'], '다시 시작')
    assert ignored['state']['mode'] == 'ended' and not ignored['audio']['listen']


def test_absolute_count_clarification_and_replay_do_not_convert_to_grams(context):
    state = turn(context, 'start')['state']
    partial = turn(context, 'utterance', state, '두부 줄일게')
    assert partial['state']['pending_ingredient_id'] == 1 and partial['state']['draft'] == []
    result = turn(context, 'utterance', partial['state'], '반 모요')
    assert result['state']['draft'] == [{'ingredient_id': 1, 'quantity': .5, 'unit': '모'}]
    assert result['nutrition_status'] == 'pending' and not result['persisted']
    again = turn(context, 'utterance', result['state'], '두부 반 모만 쓸게')
    assert again['state']['draft'] == result['state']['draft']
    assert turn(context, 'utterance', partial['state'], '반 모요') == result
    assert 'quantity_g' not in json.dumps(result)


@pytest.mark.parametrize('text', ['두부 한 모면 충분해?', '두부 한 모 쓰지 마', '두부 한 모 안 넣을게',
    '두부 한 모 더 넣을게', '두부 한 모 또는 두 모 쓸게', '두부 100g 쓸게',
    '두부 -1모 쓸게', '두부 한 모랑 버섯 두 개 넣을게', '두부 빼지마',
    '두부 빼줘 그리고 다음 단계', '두부 반모 넣어도 안전해?', '두부 두모 말고 한모 쓸게',
    '버섯 넣는 순서 알려줘'])
def test_questions_negations_ambiguous_and_relative_quantities_never_edit(context, text):
    state = turn(context, 'start')['state']
    result = turn(context, 'utterance', state, text)
    assert result['state']['draft'] == []
    assert result['effect'] != 'draft_updated'


def test_remove_and_allergy_and_unreviewed_substitution(context):
    state = turn(context, 'start')['state']
    context['blocked_ids'] = [1]
    forbidden = turn(context, 'utterance', state, '두부 한 모 쓸게')
    assert forbidden['reason_code'] == 'allergy_or_constraint' and not forbidden['state']['draft']
    removed = turn(context, 'utterance', state, '두부 빼줘')
    assert removed['effect'] == 'draft_updated' and removed['state']['draft'][0]['quantity'] == 0
    substitute = turn(context, 'utterance', state, '두부 대신 버섯 써도 돼?')
    assert substitute['reason_code'] == 'reviewed_substitution_unavailable' and not substitute['state']['draft']


def test_model_can_only_select_evidence_not_change_step_or_draft(context):
    state = turn(context, 'start')['state']
    result = turn(context, 'utterance', state, '버섯은 언제 넣어?', selector=lambda *_: 1)
    assert result['sources'][0]['text'] == context['steps'][1]
    assert result['state'] == state
    for bad in (True, -1, 200, 'new unsafe cooking instruction'):
        result = turn(context, 'utterance', state, '온도는?', selector=lambda *_: bad)
        assert result['sources'] == [] and result['reason_code'] == 'question_not_grounded'
    changed = turn(context, 'utterance', state, '두부 반 모만 쓸게')['state']
    result = turn(context, 'utterance', changed, '얼마나 익혀?', selector=lambda *_: 1)
    assert result['reason_code'] == 'changed_recipe_requires_review'
    assert not result['sources']


def test_unlinked_stale_context_forged_ingredient_and_complete(context):
    state = turn(context, 'start')['state']
    complete = turn(context, 'complete', state)
    assert complete['effect'] == 'review_usage' and not complete['persisted']
    context['version'] = 'b' * 64
    with pytest.raises(StaleDialogue):
        turn(context, 'next', state)
    context['version'] = 'a' * 64
    forged = deepcopy(state)
    forged['draft'] = [{'ingredient_id': 999, 'quantity': 1., 'unit': '개'}]
    with pytest.raises(ValueError):
        turn(context, 'repeat', forged)
    context['steps'] = []
    context['instructions_status'] = 'unlinked'
    result = turn(context, 'next', state)
    assert result['sources'] == [] and result['state']['step_index'] == 0


def create_cooking(client, headers):
    rec = client.post('/api/recommendations', headers=headers, json=payload()).json
    meal = client.post('/api/meal-sessions', headers=headers, json=payload()).json
    created = client.post('/api/cooking-sessions', headers=headers, json=dict(
        meal_session_id=meal['session_id'], recommendation_request_id=rec['request_id'],
        recipe_id=rec['recommendations'][0]['recipe_id']))
    assert created.status_code == 201, created.json
    return created.json['id']


def test_authenticated_http_scoping_validation_and_no_writes(store, monkeypatch):
    from app.b_runtime import internal_app
    from app.services import cooking_dialogue_api
    monkeypatch.setattr(cooking_dialogue_api, 'select_step', lambda *_: None)
    client = internal_app('synthetic-fake').test_client()
    headers = login(client)
    sid = create_cooking(client, headers)
    path = f'/api/cooking-sessions/{sid}/dialogue'
    request = {'request_id': 'start-1', 'action': 'start'}
    with closing(open_db()) as db:
        before = '\n'.join(db.iterdump())
    assert client.post(path, json=request).status_code == 401
    other = login(client, 'synthetic-b-other', 2)
    assert client.post(path, json=request, headers=other).status_code == 403
    assert client.post(path, headers=headers, json={**request, 'steps': ['unsafe']}).status_code == 400
    assert client.post(path, headers=headers, json={**request, 'text': 'private'}).status_code == 400
    response = client.post(path, json=request, headers=headers)
    assert response.status_code == 200, response.json
    assert response.headers['Cache-Control'] == 'no-store'
    state = response.json['state']
    complete = client.post(path, headers=headers, json=dict(request_id='complete-1', action='complete', state=state))
    assert complete.json['effect'] == 'review_usage'
    with closing(open_db()) as db:
        entries = json.loads(db.execute('SELECT ingredients_json FROM cooking_sessions WHERE id=?', (sid,)).fetchone()[0])
        name = db.execute('SELECT name FROM ingredients WHERE id=?', (entries[0]['ingredient_id'],)).fetchone()[0]
    removal = client.post(path, headers=headers, json=dict(
        request_id='remove-1', action='utterance', text=f'{name} 빼줘', state=state))
    assert removal.status_code == 200 and removal.json['effect'] == 'draft_updated'
    assert removal.json['state']['draft'][0]['quantity'] == 0
    with closing(open_db()) as db:
        after = '\n'.join(db.iterdump())
    # Login for the other household is the only intentional write above.
    assert [line for line in before.splitlines() if 'auth_sessions' not in line] == [
        line for line in after.splitlines() if 'auth_sessions' not in line]
    forged = {**state, 'cooking_session_id': sid + 1}
    assert client.post(path, headers=headers, json=dict(request_id='bad-1', action='repeat', state=forged)).status_code == 409
    from app.main import app
    local = app.test_client()
    assert local.post(path, json=request).status_code == 401
    assert local.post(path, json=request, headers=headers).status_code == 200
    with closing(open_db()) as db, db:
        db.execute('UPDATE cooking_sessions SET planned_servings=planned_servings+1 WHERE id=?', (sid,))
    stale = client.post(path, headers=headers, json=dict(request_id='stale-1', action='repeat', state=state))
    assert stale.status_code == 409 and stale.json['code'] == 'dialogue_context_changed'
    with closing(open_db()) as db, db:
        db.execute("UPDATE cooking_sessions SET status='completed' WHERE id=?", (sid,))
    assert client.post(path, json=request, headers=headers).json['code'] == 'cooking_not_active'


def test_outer_b_dispatcher_accepts_dialogue(store):
    from app.b_runtime import create_app, internal_app
    inner = internal_app('synthetic-fake').test_client()
    headers = login(inner)
    sid = create_cooking(inner, headers)
    outer = create_app().test_client()
    result = outer.post(f'/api/cooking-sessions/{sid}/dialogue', headers=headers,
                        json={'request_id': 'outer-start', 'action': 'start'})
    assert result.status_code == 200, result.json
    assert result.json['state']['cooking_session_id'] == sid


@pytest.mark.parametrize('text,intent', [('다 했으니 이어서 알려줄래', 'next'),
    ('아까 설명을 못 들었어', 'repeat'), ('좀 쉬었다 하자', 'pause'),
    ('요리는 끝났고 사용량 확인하자', 'complete')])
def test_natural_control_interpretation(context, text, intent):
    state = turn(context, 'start')['state']
    understood = {'intent': intent, 'ingredient_id': 0, 'quantity_text': '', 'step_index': -1}
    result = advance(context, DialogueRequest(request_id='natural', action='utterance', text=text, state=state),
                     interpret=lambda *_: understood)
    assert result['intent'] == intent
    assert result['interpretation_source'] == ('rules' if intent == 'pause' else 'local_ai')


def test_ai_quantity_is_grounded_and_confirmed(context):
    state = turn(context, 'start')['state']
    parsed = {'intent': 'change_quantity', 'ingredient_id': 1, 'quantity_text': '반 모', 'step_index': -1}
    def ask(text, state):
        return advance(context, DialogueRequest(request_id='natural', action='utterance', text=text, state=state),
                       interpret=lambda *_: parsed)
    proposal = ask('두부 사용량을 반 모로 줄여줄래', state)
    assert proposal['state']['draft'] == [] and proposal['state']['pending_ai_change']['quantity'] == .5
    confirmed = turn(context, 'utterance', proposal['state'], '응')
    assert confirmed['effect'] == 'draft_updated' and confirmed['state']['draft'][0]['quantity'] == .5
    rejected = turn(context, 'utterance', proposal['state'], '아니요')
    assert rejected['state']['draft'] == [] and rejected['state']['pending_ai_change'] is None
    ambiguous = ask('두부 한 모 또는 반 모 쓸까', state)
    assert ambiguous['state']['pending_ai_change'] is None and ambiguous['state']['draft'] == []
    question = ask('두부 반 모면 충분해?', state)
    assert question['state']['pending_ai_change'] is None


def test_natural_negation_pause_and_missing_source_are_safe(context):
    state = turn(context, 'start')['state']
    result = advance(context, DialogueRequest(request_id='negative', action='utterance', text='다음 단계로 가지 말아줘', state=state),
                     interpret=lambda *_: {'intent': 'next', 'ingredient_id': 0, 'quantity_text': '', 'step_index': -1})
    assert result['state']['step_index'] == 0
    result = advance(context, DialogueRequest(request_id='facts', action='utterance', text='뭐가 들어가는 요리야', state=state),
                     interpret=lambda *_: {'intent': 'ingredients', 'ingredient_id': 0, 'quantity_text': '', 'step_index': -1})
    assert '두부' in result['answer'] and result['sources'] == []
    context['steps'] = []
    context['instructions_status'] = 'unlinked'
    result = advance(context, DialogueRequest(request_id='unsupported', action='utterance', text='몇 도로 익혀', state=state),
                     interpret=lambda *_: {'intent': 'question', 'ingredient_id': 0, 'quantity_text': '', 'step_index': -1})
    assert result['reason_code'] == 'question_not_grounded' and not result['sources']


def test_quantity_unit_must_match_verified_inventory(context):
    context['allowed_units'] = {1:['모'], 2:['송이']}
    state = turn(context,'start')['state']
    result = turn(context,'utterance',state,'두부 한 송이만 쓸게')
    assert result['reason_code'] == 'unit_confirmation_required' and result['state']['draft'] == []
    result = turn(context,'utterance',state,'두부 반 모만 쓸게')
    assert result['effect'] == 'draft_updated'


def test_busy_inference_does_not_block_local_dialogue_controls(store, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    import app.b_runtime as runtime
    monkeypatch.setenv('KINI_COOKING_LOCAL_AI','1')
    entered, release = Event(), Event()
    def bounded(operation, args, budget):
        if args and args[1] == '/api/recommendations':
            entered.set()
            assert release.wait(5)
        return ({'status':'test-only'},200)
    monkeypatch.setattr(runtime,'bounded',bounded)
    app=runtime.create_app()
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending=pool.submit(lambda: app.test_client().post('/api/recommendations',json={}))
        assert entered.wait(5)
        try:
            blocked=app.test_client().post('/api/cooking-sessions/17/dialogue',json={'action':'utterance','text':'어떤 재료들이 들어가'})
            assert blocked.status_code==503 and blocked.json['ai_error_code']=='busy'
            for body in ({'action':'pause'}, {'action':'utterance','text':'대화 종료'}, {'action':'silence'}):
                assert app.test_client().post('/api/cooking-sessions/17/dialogue',json=body).status_code==200
        finally:
            release.set()
        assert pending.result().status_code==200
