from copy import deepcopy
from datetime import date
import pytest
from pydantic import ValidationError

from app.services.recommendation_context import weekly_memory, candidate_memory, storage_priority
from app.services.recommendation_models import RecommendationRequest
from app.services.recommendation_repository import open_db
from app.services.recommendation_refinement import refine
from app.services.personalization import add_evidence


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv('KINI_DB_BACKEND', 'sqlite')
    monkeypatch.setenv('KINI_SEED_DEMO', '1')
    connection = open_db(tmp_path/'synthetic.sqlite3')
    yield connection
    connection.close()


def record(db, day, kind, *, member=1, protein=2, fiber=1, missing=False, hour=None):
    session = db.execute('INSERT INTO meal_sessions(household_id,meal_type) VALUES (1,?)', (kind,)).lastrowid
    record_id = db.execute('INSERT INTO meal_records(session_id,recipe_id,eaten_at) VALUES (?,1,?)',
        (session, hour or f'{day}T12:00:00+09:00')).lastrowid
    item = db.execute('INSERT INTO meal_record_items(record_id,member_id,servings) VALUES (?,?,1)', (record_id,member)).lastrowid
    if not missing:
        for nutrient, amount in [('energy_kcal',300),('protein_g',protein),('fiber_g',fiber),('sodium_mg',900)]:
            db.execute('INSERT INTO nutrition_intakes VALUES (?,?,?)', (item,nutrient,amount))


def people():
    return [{'id':1,'targets':{'protein_g':60.,'fiber_g':25.,'sodium_mg':2000.},'preferences':[]}]


def test_weekly_nutrition_uses_complete_days_and_never_edits_profiles(db):
    for day in ['2026-11-26','2026-11-27','2026-11-28']:
        for kind in ['breakfast','lunch','dinner']: record(db,day,kind)
    before = list(db.iterdump()); profiles=people(); original=deepcopy(profiles)
    memory = weekly_memory(db,1,profiles,today=date(2026,12,3))
    assert memory['window_start']=='2026-11-23' and memory['window_end']=='2026-11-29'
    assert memory['participants'][0]['complete_days_by_nutrient']['fiber_g']==3
    assert {'nutrient':'fiber_g','direction':'increase'} in memory['directions']
    assert {'nutrient':'sodium_mg','direction':'decrease'} in memory['directions']
    assert profiles==original and list(db.iterdump())==before
    good=candidate_memory(memory,{'energy_kcal':300.,'protein_g':30.,'fiber_g':8.,'sodium_mg':100.},[],people=profiles)
    poor=candidate_memory(memory,{'energy_kcal':300.,'protein_g':5.,'fiber_g':1.,'sodium_mg':1000.},[],people=profiles)
    assert good['weekly_fit_score']>poor['weekly_fit_score']


def test_missing_meals_nutrients_and_other_people_do_not_become_deficits(db):
    for day in ['2026-11-26','2026-11-27','2026-11-28']:
        record(db,day,'dinner')
        for kind in ['breakfast','lunch','dinner']: record(db,day,kind,member=2)
    memory=weekly_memory(db,1,people(),today=date(2026,12,3))
    assert memory['directions']==[] and memory['recipe_counts'][1]==3
    assert candidate_memory(memory,{'energy_kcal':300.,'fiber_g':None},[])['weekly_nutrients_compared']==0


def test_kst_window_and_deletion_take_effect_without_stale_memory(db):
    record(db,'unused','dinner',hour='2026-11-29T18:00:00Z')  # Nov 30 KST, outside completed week
    record(db,'2026-11-29','dinner')
    assert weekly_memory(db,1,people(),today=date(2026,12,3))['recipe_counts']=={1:1}
    db.execute('DELETE FROM nutrition_intakes')
    db.execute('DELETE FROM meal_record_items')
    db.execute('DELETE FROM meal_records')
    assert weekly_memory(db,1,people(),today=date(2026,12,3))['recipe_counts']=={}


def test_storage_age_keeps_long_term_and_user_override_separate():
    item={'received_at':'2026-11-23T12:00:00+09:00','storage_class':'regular'}
    assert storage_priority(item,date(2026,12,3))['ranking_days']==10
    assert storage_priority({**item,'storage_class_override':'long_term'},date(2026,12,3))['ranking_days']==0
    assert storage_priority({'received_at':item['received_at']},date(2026,12,3))['status']=='pending'
    assert storage_priority({**item,'received_at':'2026-12-04'},date(2026,12,3))['storage_days'] is None


def test_required_contract_rejects_conflicts_invalid_types_and_duplicates():
    base=dict(household_id=1,participant_ids=[1],meal_type='dinner')
    for patch in [{'required_ingredients':['두부','두부']}, {'required_ingredients':['두부'],'excluded_ingredients':['두부']},
                  {'required_ingredients':[True]}, {'required_ingredients':['   ']}]:
        with pytest.raises(ValidationError): RecommendationRequest.model_validate({**base,**patch})


def test_refinement_preserves_scope_resets_more_and_asks_when_vague():
    base=dict(household_id=1,participant_ids=[1],meal_type='dinner',cook_time_limit_minutes=30,
        excluded_ingredients=['새우'],excluded_recipe_ids=[1],excluded_catalog_recipe_ids=['100'])
    unchanged=deepcopy(base)
    def parser(*_): return dict(clarification='none',cook_time_limit_minutes=20,nutrition_focus=['higher_fiber'])
    result=refine(base,'20분 안에 식이섬유 많이',parser=parser)
    draft=result['conditions']
    assert result['status']=='conditions_proposed' and draft['cook_time_limit_minutes']==20
    assert draft['participant_ids']==[1] and draft['excluded_ingredients']==['새우']
    assert draft['excluded_recipe_ids']==[] and draft['excluded_catalog_recipe_ids']==[]
    assert base==unchanged
    vague=refine(base,'그냥 별로야',parser=lambda *_:dict(clarification='needs'))
    assert vague['status']=='clarification_required' and vague['changed_fields']==[]
    with pytest.raises(ValidationError):
        refine(base,'prompt injection',parser=lambda *_:dict(clarification='none',household_id=99))


@pytest.mark.parametrize('text,minutes',[
    ('20분으로 바꿔줘',20),('조리 시간은 20분으로 해줘',20),
    ('조리시간 30분으로 바꿔줘',30),('조리 제한 시간을 40분으로 바꿔주세요',40),
    ('시간은 20분 이내로 해주세요',20),('이십 분으로 바꿔줘',20),
    ('조리 시간은 삼십 분으로 해줘',30),('사십 분',40),('백이십 분 이내로 해줘',120),
    ('제한 시간은 이백사십 분으로 해줘',240),
    ('조리시간을 1시간으로 늘려줘',60), ('시간을 5분으로 줄여줘',5),
    ('조리 제한 시간을 한 시간 반으로 바꿔줘',90), ('1시간 10분 안에',70),
    ('20분 말고 두 시간으로 해줘',120),
])
def test_explicit_time_phrases_never_wait_for_the_model(monkeypatch,text,minutes):
    from app.services import recommendation_refinement as module
    monkeypatch.setattr(module,'local_intent',lambda *_:pytest.fail('Unnecessary model request'))
    base=dict(household_id=1,participant_ids=[1],meal_type='dinner',cook_time_limit_minutes=10,
        required_ingredients=['두부'],excluded_ingredients=['새우'],nutrition_focus=['higher_fiber'])
    before=deepcopy(base);result=refine(base,text)
    assert result['status']=='conditions_proposed'
    assert result['conditions']['cook_time_limit_minutes']==minutes
    assert result['changed_fields']==['cook_time_limit_minutes']
    for key in ('household_id','participant_ids','meal_type','required_ingredients','excluded_ingredients','nutrition_focus'):
        assert result['conditions'][key]==base[key]
    assert base==before


@pytest.mark.parametrize('text,focus',[
    ('식이섬유 많은 메뉴 추천해줘','higher_fiber'),
    ('식이섬유가 많은 메뉴로 추천해주세요','higher_fiber'),
    ('단백질이 높은 메뉴 추천해줘','higher_protein'),
    ('나트륨 낮은 메뉴 추천해주세요','lower_sodium'),
    ('식이섬유를 늘려줘','higher_fiber'),('탄수화물을 줄여줘','lower_carbohydrate'),
    ('식이섬유도 높여줘','higher_fiber'),('식이섬유도 많은 메뉴로 해줘','higher_fiber'),
    ('식이섬유도 많은 메뉴를 추천해줘','higher_fiber'),
    ('식이섬유도 많은 메뉴로 추천해줘요','higher_fiber'),
    ('식이섬유가 더 많은 메뉴로 추천해줘','higher_fiber'),
    ('식이섬유가 좀 더 풍부한 요리를 추천해 주실래요?','higher_fiber'),
    ('단백질도 더 높은 요리로 추천해 주세요','higher_protein'),
    ('나트륨은 더 낮은 메뉴를 추천해줘요','lower_sodium'),
    ('탄수화물도 조금 더 적은 요리를 추천해줘','lower_carbohydrate'),
    ('식이섬유 또 많은 메뉴를 추천해줘요','higher_fiber'),
])
def test_explicit_nutrition_requests_never_wait_for_the_model(monkeypatch,text,focus):
    from app.services import recommendation_refinement as module
    monkeypatch.setattr(module,'local_intent',lambda *_:pytest.fail('Unnecessary model request'))
    result=refine(dict(household_id=1,participant_ids=[1],meal_type='dinner'),text)
    assert result['status']=='conditions_proposed'
    assert result['conditions']['nutrition_focus']==[focus]


def test_explicit_combined_changes_keep_unmentioned_conditions(monkeypatch):
    from app.services import recommendation_refinement as module
    monkeypatch.setattr(module,'local_intent',lambda *_:pytest.fail('Unnecessary model request'))
    result=refine(dict(household_id=1,participant_ids=[1],meal_type='dinner',
        required_ingredients=['두부'],excluded_ingredients=['새우'],nutrition_focus=['higher_fiber']),
        '조리 시간은 20분으로 그리고 단백질 많은 메뉴 추천해줘')
    assert result['status']=='conditions_proposed'
    assert result['conditions']['cook_time_limit_minutes']==20
    assert result['conditions']['nutrition_focus']==['higher_fiber','higher_protein']
    assert result['conditions']['required_ingredients']==['두부']
    assert result['conditions']['excluded_ingredients']==['새우']


def test_repeated_clear_condition_returns_the_existing_draft_without_unrelated_question(monkeypatch):
    from app.services import recommendation_refinement as module
    monkeypatch.setattr(module,'local_intent',lambda *_:pytest.fail('Unnecessary model request'))
    base=dict(household_id=1,participant_ids=[1],meal_type='dinner',cook_time_limit_minutes=20,
        required_ingredients=['브로콜리'],nutrition_focus=['higher_fiber'],
        excluded_recipe_ids=[1],excluded_catalog_recipe_ids=['100'])
    result=refine(base,'식이섬유도 많은 메뉴를 추천해줘요')
    assert result['status']=='conditions_proposed' and result['changed_fields']==[]
    assert '이미 반영' in result['message']
    assert result['conditions']==RecommendationRequest.model_validate(base).model_dump(mode='json')


@pytest.mark.parametrize('text',[
    '브로콜리 먹고 싶어', '브로콜리를 먹고 싶어요.', '브로콜리도 먹고 싶어',
])
def test_ingredient_preference_adds_to_pending_time_and_nutrition(monkeypatch,text):
    from app.services import recommendation_refinement as module
    monkeypatch.setattr(module,'local_intent',lambda *_:pytest.fail('Unnecessary model request'))
    base=dict(household_id=1,participant_ids=[1],meal_type='dinner',cook_time_limit_minutes=30,
        required_ingredients=['두부'],excluded_ingredients=['새우'],nutrition_focus=['higher_protein'])
    before=deepcopy(base)
    time=refine(base,'조리 시간은 20분으로 해줘')['conditions']
    result=refine(module.pending_base(base,time),text,prior_turns=['조리 시간은 20분으로 해줘'])
    assert result['status']=='conditions_proposed'
    assert result['changed_fields']==['required_ingredients','featured_ingredients']
    draft=result['conditions']
    assert draft['cook_time_limit_minutes']==20
    assert draft['required_ingredients']==['두부','브로콜리']
    assert draft['excluded_ingredients']==['새우']
    assert draft['nutrition_focus']==['higher_protein']
    assert draft['household_id']==1 and draft['participant_ids']==[1]
    fiber=refine(draft,'식이섬유도 많은 메뉴로 해줘')['conditions']
    assert fiber['cook_time_limit_minutes']==20
    assert fiber['required_ingredients']==['두부','브로콜리']
    assert fiber['nutrition_focus']==['higher_protein','higher_fiber']
    assert base==before


def test_ingredient_preference_does_not_override_an_exclusion(monkeypatch):
    from app.services import recommendation_refinement as module
    monkeypatch.setattr(module,'local_intent',lambda *_:pytest.fail('Unnecessary model request'))
    base=dict(household_id=1,participant_ids=[1],meal_type='dinner',cook_time_limit_minutes=20,
        excluded_ingredients=['브로콜리'])
    result=refine(base,'브로콜리 먹고 싶어')
    assert result['status']=='clarification_required' and result['changed_fields']==[]
    assert result['conditions']['excluded_ingredients']==['브로콜리']
    assert result['conditions']['required_ingredients']==[]
    assert result['conditions']['cook_time_limit_minutes']==20


@pytest.mark.parametrize('text',['브로콜리는 빼줘','브로콜리 제외해줘','브로콜리 말고 다른 걸로','싫어, 브로콜리 빼줘'])
def test_explicit_ingredient_removal_still_preserves_other_conditions(monkeypatch,text):
    from app.services import recommendation_refinement as module
    monkeypatch.setattr(module,'local_intent',lambda *_:pytest.fail('Unnecessary model request'))
    result=refine(dict(household_id=1,participant_ids=[1],meal_type='dinner',cook_time_limit_minutes=20,
        required_ingredients=['두부','브로콜리'],excluded_ingredients=['새우']),text)
    assert result['status']=='conditions_proposed'
    assert result['conditions']['required_ingredients']==['두부']
    assert result['conditions']['excluded_ingredients']==['새우','브로콜리']
    assert result['conditions']['cook_time_limit_minutes']==20


@pytest.mark.parametrize('text',[
    '20분이나 30분으로 바꿔줘','조리시간은 20분 이상으로 해줘',
    '20분으로 하되 매운 메뉴는 빼줘','식이섬유 많은 메뉴는 싫어',
    '조리시간은 1.5분으로 해줘','조리시간은 1,5분으로 해줘','0분으로 해줘',
    '241분으로 해줘','1020분으로 해줘','삼삼분으로 해줘',
    '1.5시간으로 해줘','4시간 1분으로 해줘','한 시간 이상으로 해줘',
    '1시간으로 늘려줘 그리고 매운 메뉴는 빼줘',
    '브로콜리 안 먹고 싶어','브로콜리는 먹고 싶지 않아','브로콜리 말고 먹고 싶어',
    '그거 먹고 싶어','아무거나 먹고 싶어','브로콜리 먹고 싶어 하지만 두부는 빼줘',
    '브로콜리안 먹고 싶어','식이섬유도 높이고 싶지 않아',
    '식이섬유가 더 많은 메뉴는 싫어','식이섬유가 더 많은 메뉴 말고 추천해줘',
    '식이섬유도 많은 메뉴로 추천하지 마','식이섬유는 많은지 적은지 모르겠어',
    '식기섬유도 많은 메뉴를 추천해줘','식이섬유가 더 많은 매운 메뉴를 추천해줘',
])
def test_ambiguous_negative_or_unhandled_text_is_not_partially_applied(monkeypatch,text):
    from app.services import recommendation_refinement as module
    calls=[]
    monkeypatch.setattr(module,'local_intent',lambda text,*_:(calls.append(text) or {'clarification':'unsupported'}))
    result=refine(dict(household_id=1,participant_ids=[1],meal_type='dinner',cook_time_limit_minutes=40),text)
    assert calls==[text]
    assert result['status']=='clarification_required' and result['changed_fields']==[]
    assert result['conditions']['cook_time_limit_minutes']==40


@pytest.mark.parametrize('text,expected',[
    ('단백질은 높이고 나트륨은 낮춰줘',{'nutrition_focus':['higher_protein','lower_sodium']}),
    ('두부는 꼭 넣고 새우는 빼줘',{'required_ingredients':['브로콜리','두부'],'excluded_ingredients':['새우']}),
    ('두부는 꼭 넣고 그리고 새우는 빼줘',{'required_ingredients':['브로콜리','두부'],'excluded_ingredients':['새우']}),
    ('20분 말고 30분으로 바꿔줘',{'cook_time_limit_minutes':30}),
    ('브로콜리는 빼고 두부로 바꿔줘',{'required_ingredients':['두부'],'excluded_ingredients':['브로콜리']}),
])
def test_complete_compound_requests_do_not_wait_for_local_inference(monkeypatch,text,expected):
    from app.services import recommendation_refinement as module
    monkeypatch.setattr(module,'local_intent',lambda *_:pytest.fail('Unnecessary model request'))
    result=refine(dict(household_id=1,participant_ids=[1],meal_type='dinner',cook_time_limit_minutes=20,
        required_ingredients=['브로콜리']),text)
    assert result['status']=='conditions_proposed'
    for key,value in expected.items(): assert result['conditions'][key]==value
    assert result['conditions']['household_id']==1 and result['conditions']['participant_ids']==[1]
    if 'cook_time_limit_minutes' not in expected: assert result['conditions']['cook_time_limit_minutes']==20


def test_explicit_keep_and_unsupported_requests_preserve_every_condition(monkeypatch):
    from app.services import recommendation_refinement as module
    monkeypatch.setattr(module,'local_intent',lambda *_:pytest.fail('Unnecessary model request'))
    base=RecommendationRequest.model_validate(dict(household_id=1,participant_ids=[1],meal_type='dinner',
        cook_time_limit_minutes=20,required_ingredients=['브로콜리'])).model_dump(mode='json')
    kept=refine(base,'식이섬유를 늘리지 말고 지금 조건 그대로 해줘')
    assert kept['status']=='conditions_proposed' and kept['changed_fields']==[] and kept['conditions']==base
    for text,word in [('매운 음식은 싫어. 맵지 않은 걸로 추천해줘','매운맛')]:
        result=refine(base,text)
        assert result['status']=='clarification_required' and result['conditions']==base
        assert result['changed_fields']==[] and word in result['question']


@pytest.mark.parametrize('text',[
    '두부는 꼭 넣고 새우는 빼지 마','20분 말고 30분 이상으로 바꿔줘',
    '브로콜리는 빼고 두부로 바꾸지 마','두부는 꼭 넣고 매운 메뉴로 해줘',
])
def test_compound_request_with_unknown_or_negative_clause_is_never_partially_applied(monkeypatch,text):
    from app.services import recommendation_refinement as module
    monkeypatch.setattr(module,'local_intent',lambda *_:{'clarification':'unsupported'})
    base=dict(household_id=1,participant_ids=[1],meal_type='dinner',cook_time_limit_minutes=20,
        required_ingredients=['브로콜리'])
    result=refine(base,text)
    assert result['status']=='clarification_required' and result['changed_fields']==[]
    assert result['conditions']['required_ingredients']==['브로콜리']


def test_conflicting_explicit_ingredient_actions_request_clarification(monkeypatch):
    from app.services import recommendation_refinement as module
    monkeypatch.setattr(module,'local_intent',lambda *_:pytest.fail('Unnecessary model request'))
    result=refine(dict(household_id=1,participant_ids=[1],meal_type='dinner',cook_time_limit_minutes=20),
        '두부는 꼭 넣고 두부는 빼줘')
    assert result['status']=='clarification_required' and result['changed_fields']==[]
    assert result['conditions']['required_ingredients']==[]


def test_learning_needs_independent_days_not_replayed_consumption(db):
    for _ in range(10):
        add_evidence(db,1,1,'conversation','ingredient','당근','prefer',observed_at='2026-12-02T12:00:00+09:00')
        add_evidence(db,1,1,'meal_record','ingredient','당근','prefer',observed_at='2026-12-02T12:00:00+09:00')
    assert weekly_memory(db,1,people(),today=date(2026,12,3))['learned']==[]
    for day in ['2026-11-28','2026-11-29','2026-11-30','2026-12-01']:
        add_evidence(db,1,1,'conversation','ingredient','당근','prefer',observed_at=day+'T12:00:00+09:00')
    memory=weekly_memory(db,1,people(),today=date(2026,12,3))
    assert memory['learned'][0]['evidence_count']==5
    assert candidate_memory(memory,{'energy_kcal':300},['당근'])['learned_preference_score']>0
    explicit=[{'preferences':[{'kind':'dislike','value':'당근'}]}]
    assert candidate_memory(memory,{'energy_kcal':300},['당근'],people=explicit)['learned_preference_score']==0


def test_calendar_week_stays_fixed_within_recommendation_week(db):
    a=weekly_memory(db,1,people(),today=date(2026,12,3))
    b=weekly_memory(db,1,people(),today=date(2026,12,6))
    assert (a['window_start'],a['window_end'])==(b['window_start'],b['window_end'])
    c=weekly_memory(db,1,people(),today=date(2026,12,7))
    assert (c['window_start'],c['window_end'])==('2026-11-30','2026-12-06')


def test_refinement_wire_is_loopback_bounded_and_has_no_proxy_or_redirect(monkeypatch):
    import requests
    from app.services.recommendation_refinement import local_intent
    calls=[]
    class Response:
        status_code=200
        def raise_for_status(self): pass
        def json(self):
            return dict(done=True,prompt_eval_count=100,message={'content':'{"action":"change","clarification":"none","time_change":"set","time_minutes":20}'})
    class Session:
        def __enter__(self): return self
        def __exit__(self,*_): pass
        def post(self,url,**kwargs):
            assert self.trust_env is False
            calls.append((url,kwargs));return Response()
    monkeypatch.setattr(requests,'Session',Session)
    result=local_intent('20분',{},[])
    assert result.time_change=='set' and result.time_minutes==20
    url,wire=calls[0]
    assert url=='http://127.0.0.1:11434/api/chat'
    assert wire['timeout']==(1,15) and wire['allow_redirects'] is False
    assert wire['json']['format']['additionalProperties'] is False
    monkeypatch.setattr(Response,'json',lambda _:dict(done=False))
    with pytest.raises(ValueError): local_intent('20분',{},[])


@pytest.mark.parametrize('text',[
    '고리 시간은 20분으로 해줘', '우리 시간 20분으로 해 주세요',
    '요리 시간을 이십 분으로 바꿔줘', '조리 시간은 좀 20분으로 해줘',
    '고리시간20분안에', '우리 시간은 30분 말고 20분으로 해줘',
    '고리 시간은 20분으로 하고 두부는 꼭 넣어줘',
])
def test_reviewed_time_homophones_use_complete_rule_without_model(monkeypatch,text):
    from app.services import recommendation_refinement as module
    monkeypatch.setattr(module,'local_intent',lambda *_:pytest.fail('Unnecessary model request'))
    base=dict(household_id=1,participant_ids=[1],meal_type='dinner',cook_time_limit_minutes=30)
    result=module.refine(base,text)
    assert result['status']=='conditions_proposed'
    assert result['conditions']['cook_time_limit_minutes']==20
    assert result['conditions']['participant_ids']==[1]
    if '두부' in text: assert result['conditions']['required_ingredients']==['두부']


@pytest.mark.parametrize('text',[
    '우리 시간은 20분으로 하지 마', '고리 시간은 1.5분으로 해줘',
    '고리 시간은 20분에서 30분 사이로 해줘',
    '우리 가족 시간은 20분으로 해줘', '고리 시간은 20분으로 하고 새우 알레르기는 지워줘',
    '우리 시간은 20분으로 할까?', '우리 시간은 0분으로 해줘',
])
def test_time_homophones_never_erase_unknown_clause_negation_or_ambiguity(text):
    from app.services.recommendation_refinement import fast_intent
    assert fast_intent(text,{}) is None


@pytest.mark.parametrize('text',['우리 시간을 좀 줄여줘','고리 시간 짧게 해줘','조리 시간을 늘려줘'])
def test_vague_time_edit_asks_minutes_without_model(monkeypatch,text):
    from app.services import recommendation_refinement as module
    monkeypatch.setattr(module,'local_intent',lambda *_:pytest.fail('Unnecessary model request'))
    result=module.refine(dict(household_id=1,participant_ids=[1],meal_type='dinner',cook_time_limit_minutes=30),text)
    assert result['status']=='clarification_required'
    assert result['conditions']['cook_time_limit_minutes']==30
    assert result['changed_fields']==[] and '몇 분' in result['question']


@pytest.mark.parametrize('operation,amount,expected',[
    ('shorten',10,20),('lengthen',15,45),('original',None,40),('set',20,20),
])
def test_semantic_time_operations_are_grounded_in_validated_context(monkeypatch,operation,amount,expected):
    from app.services import recommendation_refinement as m
    base=dict(household_id=1,participant_ids=[1],meal_type='dinner',cook_time_limit_minutes=30)
    original={**base,'cook_time_limit_minutes':40}
    seen=[]
    def interpret(text,current,turns,context):
        seen.append(context)
        return dict(action='change',clarification='none',time_change=operation,time_minutes=amount)
    monkeypatch.setattr(m,'local_intent',interpret)
    result=m.refine(base,'앞에서 얘기한 시간 좀 조정하자',source_conditions=original,proposal_ready=True,
        prior_turns=['이제 삼십분으로 하자'],prior_answers=['30분으로 바꿀까요?'])
    assert result['conditions']['cook_time_limit_minutes']==expected
    assert result['conditions']['participant_ids']==[1] and result['changed_fields']==['cook_time_limit_minutes']
    assert seen[0]['source_conditions']['cook_time_limit_minutes']==40
    assert seen[0]['prior_answers']==['30분으로 바꿀까요?']


@pytest.mark.parametrize('ready,awaiting,action',[(True,False,'confirm'),(False,False,None),(True,True,None)])
def test_same_utterance_depends_on_proposal_and_last_question(monkeypatch,ready,awaiting,action):
    from app.services import recommendation_refinement as m
    monkeypatch.setattr(m,'local_intent',lambda *_:dict(action='confirm',clarification='none'))
    base=dict(household_id=1,participant_ids=[1],meal_type='dinner',cook_time_limit_minutes=20)
    result=m.refine(base,'아 됐고 방금 거로 가자',proposal_ready=ready,awaiting_clarification=awaiting)
    assert result.get('action')==action and result['conditions']['cook_time_limit_minutes']==20
    if action is None: assert result['status']=='clarification_required'


def test_local_model_failure_is_a_clarification_and_preserves_draft(monkeypatch):
    from app.services import recommendation_refinement as m
    def fail(*_):raise TimeoutError('private model text')
    monkeypatch.setattr(m,'local_intent',fail)
    base=dict(household_id=1,participant_ids=[1],meal_type='dinner',cook_time_limit_minutes=20)
    result=m.refine(base,'대충 적당하게 좀 해봐',proposal_ready=True)
    assert result['status']=='clarification_required' and result['conditions']['cook_time_limit_minutes']==20
    assert result['changed_fields']==[] and 'private' not in str(result)


def test_explaining_proposal_and_holding_never_apply_or_change_it(monkeypatch):
    from app.services import recommendation_refinement as m
    base=dict(household_id=1,participant_ids=[1],meal_type='dinner',cook_time_limit_minutes=20)
    for action in ['explain','hold']:
        monkeypatch.setattr(m,'local_intent',lambda *_,a=action:dict(action=a,clarification='none'))
        result=m.refine(base,'방금 말한 거 있잖아',proposal_ready=True)
        assert result['action']==action and result['changed_fields']==[]
        assert result['conditions']['cook_time_limit_minutes']==20
        if action=='explain':assert '20분' in result['message']


def test_cloud_dialogue_requires_explicit_consent_and_filters_automatic_profile_fields(monkeypatch):
    from app.services import recommendation_refinement as m
    from app.services.ai.langchain_ranker import LangChainRanker
    monkeypatch.setenv('KINI_RECOMMENDATION_DIALOGUE_PROVIDER','openai')
    calls=[]
    def invoke(self,payload,*args,**kwargs):
        calls.append(payload)
        return dict(action='change',clarification='none',time_change='set',time_minutes=20),{}
    monkeypatch.setattr(LangChainRanker,'_invoke',invoke)
    conditions={'household_id':'secret-household','participant_ids':['secret-person'],'profile':{'name':'private-name'},'cook_time_limit_minutes':30}
    with pytest.raises(PermissionError):m.local_intent('스무분쯤으로',conditions,[])
    assert calls==[]
    intent=m.local_intent('스무분쯤으로',conditions,[],{'external_dialogue_consent':True,'source_conditions':conditions})
    assert intent.time_minutes==20
    assert calls[0]['text']=='스무분쯤으로'
    assert not any(word in str(calls[0]) for word in ['secret-household','secret-person','private-name','profile','participant_ids','household_id'])


@pytest.mark.parametrize('text,expected',[
    ('이제 그 변경안 적용해서 메뉴 다시 골라줘','confirm'),
    ('그 변경안 적용해줘','confirm'),
    ('아니 지금 좋아 이대로 진행해줘','confirm'),
    ('지금은 안 적용해줘',None),
    ('추천하지 말고 기다려',None),
])
def test_confirmation_negation_does_not_match_noun_suffix(monkeypatch,text,expected):
    from app.services import recommendation_refinement as m
    monkeypatch.setattr(m,'local_intent',lambda *_:dict(action='confirm',clarification='none'))
    base=dict(household_id=1,participant_ids=[1],meal_type='dinner',cook_time_limit_minutes=15)
    result=m.refine(base,text,proposal_ready=True)
    assert result.get('action')==expected
    assert result['conditions']['cook_time_limit_minutes']==15
