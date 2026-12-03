"""Synthetic stored meals: KST weeks, scope, edits, and explicit precedence."""
from datetime import date
import json

import pytest

from app.services.personalization import add_evidence
from app.services.recommendation_repository import open_db, members
from app.services.weekly_preferences import load_preferences, score_preferences, week_bounds


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv('KINI_DB_BACKEND', 'sqlite')
    monkeypatch.delenv('KINI_B_MEAL_FEEDBACK_ENABLED', raising=False)
    connection = open_db(str(tmp_path/'weekly.sqlite3'))
    yield connection
    connection.close()


def meal(db, at, member=1, recipe=1, servings=1, household=1):
    session = db.execute("INSERT INTO meal_sessions(household_id,meal_type) VALUES (?,'dinner')", (household,)).lastrowid
    record = db.execute('INSERT INTO meal_records(session_id,recipe_id,eaten_at) VALUES (?,?,?)', (session,recipe,at)).lastrowid
    db.execute('INSERT INTO meal_record_items(record_id,member_id,servings) VALUES (?,?,?)', (record,member,servings))
    return record


def score(db, ids=(1,), today=date(2026,12,3), recipe=1, names=('당근',)):
    people = members(db,1,list(ids))
    state = load_preferences(db,1,people,today=today)
    return state, score_preferences(state,people,recipe,names)


def test_two_completed_weeks_are_required_and_partial_nutrition_is_allowed(db):
    meal(db,'2026-11-25T12:00:00+09:00')
    assert score(db)[1][0] == 0
    meal(db,'2026-11-18T12:00:00+09:00')
    state, (points, signals, _, recurring) = score(db)
    assert points > 0 and recurring
    assert signals[-1]['consecutive_weeks'] == 2
    assert state['previous_week_start'] == '2026-11-16'
    assert state['week_start'] == '2026-11-23'
    assert db.execute('SELECT count(*) FROM nutrition_intakes').fetchone()[0] == 0


def test_same_week_multiple_meals_do_not_replace_missing_previous_week(db):
    for day in (23,24,25,26,27):
        meal(db,f'2026-11-{day}T12:00:00+09:00')
    assert not score(db)[1][3]


def test_current_week_does_not_count_and_monday_advances_the_window(db):
    meal(db,'2026-11-25T12:00:00+09:00')
    meal(db,'2026-12-02T12:00:00+09:00')
    assert not score(db)[1][3]
    assert score(db,today=date(2026,12,7))[1][3]
    assert week_bounds(date(2027,1,4)) == (date(2026,12,21),date(2026,12,28),date(2027,1,4))


def test_kst_sunday_monday_boundary(db):
    meal(db,'2026-11-22T14:59:59Z')  # Sunday 23:59:59 KST, first week.
    later = meal(db,'2026-11-22T15:00:00Z')  # Monday KST, second week.
    assert score(db)[1][3]
    db.execute("UPDATE meal_records SET eaten_at='2026-11-29T15:00:00Z' WHERE id=?", (later,))
    assert not score(db)[1][3]


def test_person_scope_real_consumption_and_shared_meal_dedup(db):
    meal(db,'2026-11-18',member=1)
    record = meal(db,'2026-11-25',member=2)
    assert not score(db,ids=(1,2))[1][3]  # Do not manufacture one person's two weeks.
    db.execute('INSERT INTO meal_record_items(record_id,member_id,servings) VALUES (?,?,?)', (record,1,0))
    assert not score(db)[1][3]
    db.execute('UPDATE meal_record_items SET servings=1 WHERE record_id=? AND member_id=1',(record,))
    state, result = score(db,ids=(1,2))
    assert result[3] and result[0] == score(db)[1][0]
    assert len(state['meals'][(1,1)][1]) == 1


def test_profile_dislike_and_latest_statement_override_recurring_bonus(db):
    meal(db,'2026-11-18'); meal(db,'2026-11-25')
    assert score(db)[1][3]
    add_evidence(db,1,1,'conversation','ingredient','당근','avoid',observed_at='2026-12-01')
    assert score(db)[1][0] < 0 and not score(db)[1][3]
    add_evidence(db,1,1,'conversation','ingredient','당근','prefer',observed_at='2026-12-02')
    assert score(db)[1][0] > 0
    db.execute("INSERT INTO member_preferences(member_id,kind,value) VALUES (1,'dislike','당근')")
    result = score(db)[1]
    assert result[0] == 0 and not result[3] and result[2]


def test_repeated_selection_is_not_intake_or_a_taste_rating(db):
    for _ in range(6):
        add_evidence(db,1,1,'recommendation_feedback','ingredient','당근','prefer')
        add_evidence(db,1,1,'meal_record','ingredient','당근','prefer')
    assert score(db)[1][0] == 0


def test_profile_and_source_tables_are_unchanged_and_deleted_meals_stop_counting(db):
    meal(db,'2026-11-18'); record=meal(db,'2026-11-25')
    tables=('members','member_preferences','member_allergies','member_health_constraints','member_nutrition_targets','preference_evidence','inferred_preferences')
    def snapshot():
        return {table:[tuple(row) for row in db.execute('SELECT * FROM '+table)] for table in tables}
    before=snapshot()
    assert score(db)[1] == score(db)[1]
    assert before == snapshot()
    db.execute('DELETE FROM meal_record_items WHERE record_id=?',(record,))
    db.execute('DELETE FROM meal_records WHERE id=?',(record,))
    assert not score(db)[1][3]


def test_other_household_and_future_or_invalid_dates_are_ignored(db):
    db.execute("INSERT INTO households(id,name) VALUES (2,'other')")
    db.execute("INSERT INTO members(id,household_id,name,age) VALUES (22,2,'other',30)")
    meal(db,'2026-11-18',member=22,household=2)
    meal(db,'2026-11-25',member=22,household=2)
    meal(db,'not-a-date'); meal(db,'2026-12-20')
    assert not score(db)[1][3]


def test_private_wire_contains_only_summary_no_raw_history(db):
    from app.services.ai.private_ranking import prepare_payload
    meal(db,'2026-11-18'); meal(db,'2026-11-25')
    points, _, _, recurring=score(db)[1]
    nutrient=dict(energy_kcal=100.,protein_g=10.,carbohydrate_g=5.,fat_g=1.,sodium_mg=20.)
    result=dict(profile_snapshot=members(db,1,[1]),recommendations=[dict(recipe_id=1,
        cook_time_minutes=10,nutrition_per_serving=nutrient,purchase_missing_g=0,
        ranking_facts=dict(disliked_matches=0,recent_meals_7d=1,
                           learned_preference_score=points,recurring_weekly=recurring))])
    class Inspector:
        def inspect(self, payload): return True
    wire=prepare_payload(dict(household_id=1,participant_ids=[1],meal_type='dinner',purchase_allowed=False),result,Inspector())
    encoded=json.dumps(wire)
    assert wire['candidates'][0]['recurring_weekly']
    assert wire['candidates'][0]['learned_preference_score'] > 0
    assert all(key not in encoded for key in ('record_id','member_id','2026-11-18','eaten_at','household_id'))


def test_account_evaluation_edits_supersede_recurrence_without_duplicate_weight(db):
    from app.services.local_identity import create_account
    meal(db,'2026-11-18'); record=meal(db,'2026-11-25')
    account=create_account(db,'weekly-user','synthetic-password',1)
    db.execute("INSERT INTO meal_account_feedback(record_id,account_id,taste) VALUES (?,?,'good')",(record,account))
    result=score(db)[1]
    assert result[3] and result[0] == 2  # A rating is not counted again as a sample.
    db.execute("UPDATE meal_account_feedback SET taste='bad' WHERE record_id=?",(record,))
    result=score(db)[1]
    assert result[0] < 0 and not result[3]
    db.execute("DELETE FROM meal_account_feedback WHERE record_id=?",(record,))
    assert score(db)[1][3]  # Removing the rating leaves the actual meal history.


def test_internal_recommendation_uses_kst_policy_and_keeps_safety(db, monkeypatch):
    from app.services import recommendation_engine as engine
    monkeypatch.setattr(engine,'kst_today',lambda:date(2026,12,3))
    req=dict(household_id=1,participant_ids=[1],meal_type='dinner',purchase_allowed=True)
    before=engine.recommend(db,req,persist=False)
    baseline=next(c for c in before['recommendations'] if c['recipe_id']==1)
    meal(db,'2026-11-18'); meal(db,'2026-11-25')
    after=engine.recommend(db,req,persist=False)
    candidate=next(c for c in after['recommendations'] if c['recipe_id']==1)
    assert candidate['personalization_score'] > baseline['personalization_score']
    assert candidate['ranking_facts']['recurring_weekly']
    db.execute("INSERT INTO member_allergies VALUES (1,'당근')")
    unsafe=engine.recommend(db,req,persist=False)
    assert all(c['recipe_id']!=1 for c in unsafe['recommendations'])
