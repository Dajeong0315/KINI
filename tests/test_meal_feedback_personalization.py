"""One shared evaluation, current-fact ranking, and safety on synthetic SQLite."""
from pathlib import Path

import pytest

from app.services.recommendation_repository import open_db
from app.services.recommendation_engine import recommend
from app.services.meal_feedback import MealFeedbackService
from app.services.meal_feedback_store import SqlFeedbackStore
from app.services.local_identity import create_account, login
from app.meal_feedback_app import load_feedback_options
from scripts.database.setup_meal_feedback import install
from test_recommendation_rules_postgres import seed_family, request


def test_edit_skip_and_guidance_change_next_recommendation_not_safety(tmp_path, monkeypatch):
    path = tmp_path / 'feedback-personalization.sqlite3'
    monkeypatch.setenv('KINI_DB_BACKEND', 'sqlite')
    monkeypatch.setenv('KINI_DB_PATH', str(path))
    monkeypatch.setenv('KINI_B_MEAL_FEEDBACK_ENABLED', '1')
    db = open_db(str(path), seed_demo=False)
    seed_family(db)
    install(db)
    db.execute("INSERT INTO recipes(id,name,servings,cook_time_minutes,spicy) VALUES (502,'second synthetic',2,15,0)")
    db.execute('INSERT INTO recipe_ingredients VALUES (502,901,200)')
    db.execute("INSERT INTO members(id,household_id,name,age) VALUES (12,1,'non-eating participant',30)")
    db.execute("INSERT INTO meal_sessions(id,household_id,meal_type) VALUES (201,1,'dinner')")
    db.executemany('INSERT INTO meal_session_participants VALUES (?,?)', [(201,11),(201,12)])
    db.execute("INSERT INTO meal_records(id,session_id,recipe_id,eaten_at) VALUES (201,201,501,'2026-11-27T12:00:00+09:00')")
    db.execute('INSERT INTO meal_record_items(record_id,member_id,servings) VALUES (201,11,1),(201,12,0)')
    # Equal prior meal counts keep variety from masking the bounded taste signal.
    db.execute("INSERT INTO meal_sessions(id,household_id,meal_type) VALUES (202,1,'dinner')")
    db.execute('INSERT INTO meal_session_participants VALUES (202,11)')
    db.execute("INSERT INTO meal_records(id,session_id,recipe_id,eaten_at) VALUES (202,202,502,'2026-11-27T12:00:00+09:00')")
    # A record with no confirmed eater is not consumption/repetition evidence.
    db.execute('INSERT INTO meal_record_items(record_id,member_id,servings) VALUES (202,11,1)')
    db.commit()
    create_account(db, 'feedback-policy-test', 'synthetic-password', 1)
    token = login(db, 'feedback-policy-test', 'synthetic-password', 1)
    options = load_feedback_options(Path(__file__).resolve().parents[1] / 'deploy/api/meal-feedback-options.v1.json')
    service = MealFeedbackService(SqlFeedbackStore().transaction, options=options)
    before = recommend(db, request(), persist=False)
    original = next(c for c in before['recommendations'] if c['recipe_id'] == 501)
    stock = [tuple(row) for row in db.execute('SELECT id,quantity_g FROM inventory_items')]
    payload = dict(status='submitted', expected_revision=0, ratings=dict(taste='taste_satisfied',
                   seasoning='seasoning_salty', difficulty='difficulty_hard'))
    saved = service.put(token, 201, 12, payload)
    assert service.put(token, 201, 11, payload) == saved
    after = recommend(db, request(), persist=False)
    candidate = next(c for c in after['recommendations'] if c['recipe_id'] == 501)
    assert candidate['scores']['total'] == pytest.approx(original['scores']['total'] + 2)
    assert candidate['nutrition_per_serving'] == original['nutrition_per_serving']
    assert [x['code'] for x in candidate['cooking_guidance']] == ['seasoning_salty','difficulty_hard']
    assert after['recommendations'][0]['recipe_id'] == 501
    with monkeypatch.context() as cap:
        cap.setattr('app.services.recommendation_engine.score_personalization', lambda *args: (15., [], []))
        capped = recommend(db, request(), persist=False)
        limited = next(c for c in capped['recommendations'] if c['recipe_id'] == 501)
        assert limited['personalization_score'] == 15
        assert limited['applied_preference_signals'] == []  # no second taste contribution
    service.put(token, 201, 11, dict(status='submitted', expected_revision=1, ratings={'taste':'taste_dissatisfied'}))
    changed = recommend(db, request(), persist=False)
    assert changed['recommendations'][0]['recipe_id'] == 502
    assert db.execute('SELECT count(*) FROM meal_feedback').fetchone()[0] == 1
    assert db.execute('SELECT count(*) FROM preference_evidence').fetchone()[0] == 0
    # Skip removes all effects; it is neither neutral nor a negative sample.
    service.put(token, 201, 12, dict(status='skipped', expected_revision=2))
    skipped = recommend(db, request(), persist=False)
    candidate = next(c for c in skipped['recommendations'] if c['recipe_id'] == 501)
    assert candidate['scores']['total'] == original['scores']['total']
    assert candidate['cooking_guidance'] == []
    service.put(token, 201, 11, payload | {'expected_revision':3})
    db.execute("INSERT INTO member_allergies VALUES (11,'synthetic')")
    db.commit()
    unsafe = recommend(db, request(), persist=False)
    assert not unsafe['recommendations']
    assert [tuple(row) for row in db.execute('SELECT id,quantity_g FROM inventory_items')] == stock
    db.close()


def test_weekly_taste_learning_is_meal_scoped_current_and_read_only(tmp_path,monkeypatch):
    from datetime import date
    from app.services.recommendation_context import weekly_memory,candidate_memory
    monkeypatch.setenv('KINI_DB_BACKEND','sqlite')
    monkeypatch.setenv('KINI_B_MEAL_FEEDBACK_ENABLED','1')
    db=open_db(tmp_path/'learning.sqlite3',seed_demo=False)
    seed_family(db);install(db)
    db.execute("INSERT INTO members(id,household_id,name,age) VALUES (12,1,'non-eater',30)")
    for rid,day in enumerate(['2026-11-29','2026-11-29','2026-11-30','2026-11-30','2026-12-01'],301):
        db.execute("INSERT INTO meal_sessions(id,household_id,meal_type) VALUES (?,1,'dinner')",(rid,))
        db.executemany('INSERT INTO meal_session_participants VALUES (?,?)',[(rid,11),(rid,12)])
        db.execute('INSERT INTO meal_records(id,session_id,recipe_id,eaten_at) VALUES (?,?,501,?)',(rid,rid,day+'T18:00:00+09:00'))
        db.executemany('INSERT INTO meal_record_items(record_id,member_id,servings) VALUES (?,?,?)',[(rid,11,1),(rid,12,0)])
        # Respondent 12 did not eat. This is a shared meal rating, not 12's taste.
        db.execute("INSERT INTO meal_feedback VALUES (?,12,'submitted','taste_satisfied',NULL,NULL,1,'2026-12-03T12:00:00+09:00')",(rid,))
    profiles=[{'id':11,'preferences':[],'targets':{}}]
    before=list(db.iterdump())
    memory=weekly_memory(db,1,profiles,today=date(2026,12,3))
    assert list(db.iterdump())==before
    learned=next(r for r in memory['learned'] if r['feature_type']=='recipe')
    assert learned['evidence_count']==5 and learned['member_id'] is None
    memory['ingredient_counts']={}  # isolate recipe ratings from familiarity
    assert candidate_memory(memory,{'energy_kcal':300},['synthetic'],recipe_id=501)['learned_preference_score']>0
    assert candidate_memory(memory,{'energy_kcal':300},['synthetic'],recipe_id=999)['learned_preference_score']==0
    assert weekly_memory(db,1,[{'id':12}],today=date(2026,12,3))['learned']==[]
    db.execute('UPDATE meal_feedback SET revision=revision+10')
    assert weekly_memory(db,1,profiles,today=date(2026,12,3))['evaluation_observations'][0]['evidence_count']==5
    db.execute("UPDATE meal_feedback SET taste='taste_dissatisfied' WHERE record_id=301")
    assert weekly_memory(db,1,profiles,today=date(2026,12,3))['learned']==[]
    db.execute("UPDATE meal_feedback SET status='skipped',taste=NULL WHERE record_id=301")
    assert weekly_memory(db,1,profiles,today=date(2026,12,3))['evaluation_observations'][0]['evidence_count']==4
    db.execute('DELETE FROM meal_feedback WHERE record_id=302')
    assert weekly_memory(db,1,profiles,today=date(2026,12,3))['evaluation_observations'][0]['evidence_count']==3
    db.close()


def test_current_screen_account_ratings_count_once_and_conflicts_do_not_infer_taste(tmp_path,monkeypatch):
    from datetime import date
    from app.services.recommendation_context import weekly_memory
    monkeypatch.setenv('KINI_DB_BACKEND','sqlite')
    monkeypatch.setenv('KINI_B_MEAL_FEEDBACK_ENABLED','0')
    db=open_db(tmp_path/'account-learning.sqlite3',seed_demo=False)
    seed_family(db)
    a=create_account(db,'first','synthetic-password',1)
    b=create_account(db,'second','synthetic-password',1)
    for rid,day in enumerate(['2026-11-29','2026-11-29','2026-11-30','2026-11-30','2026-12-01'],401):
        db.execute("INSERT INTO meal_sessions(id,household_id,meal_type) VALUES (?,1,'dinner')",(rid,))
        db.execute('INSERT INTO meal_records(id,session_id,recipe_id,eaten_at) VALUES (?,?,501,?)',(rid,rid,day+'T18:00:00+09:00'))
        db.execute('INSERT INTO meal_record_items(record_id,member_id,servings) VALUES (?,11,1)',(rid,))
        for account in (a,b):
            db.execute("INSERT INTO meal_account_feedback(record_id,account_id,taste) VALUES (?,?,'good')",(rid,account))
    profiles=[{'id':11}]
    memory=weekly_memory(db,1,profiles,today=date(2026,12,3))
    assert memory['learned'][0]['evidence_count']==5  # ten responses, five meals
    db.execute("UPDATE meal_account_feedback SET taste='bad' WHERE record_id=401 AND account_id=?",(b,))
    assert weekly_memory(db,1,profiles,today=date(2026,12,3))['learned']==[]
    db.execute("UPDATE meal_account_feedback SET taste=NULL,salt='salty'")
    assert weekly_memory(db,1,profiles,today=date(2026,12,3))['evaluation_observations']==[]
    db.execute("UPDATE meal_account_feedback SET taste='good'")
    db.execute("UPDATE meal_records SET eaten_at='2025-01-01T18:00:00+09:00'")
    assert weekly_memory(db,1,profiles,today=date(2026,12,3))['learned']==[]
    db.close()
