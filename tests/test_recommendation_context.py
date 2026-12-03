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
            return dict(done=True,prompt_eval_count=100,response='{"clarification":"none","cook_time_limit_minutes":20}')
    class Session:
        def __enter__(self): return self
        def __exit__(self,*_): pass
        def post(self,url,**kwargs):
            assert self.trust_env is False
            calls.append((url,kwargs));return Response()
    monkeypatch.setattr(requests,'Session',Session)
    result=local_intent('20분',{},[])
    assert result.cook_time_limit_minutes==20
    url,wire=calls[0]
    assert url=='http://127.0.0.1:11434/api/generate'
    assert wire['timeout']==(1,10) and wire['allow_redirects'] is False
    assert wire['json']['format']['additionalProperties'] is False
    monkeypatch.setattr(Response,'json',lambda _:dict(done=False))
    with pytest.raises(ValueError): local_intent('20분',{},[])
