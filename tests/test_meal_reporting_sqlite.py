"""SQLite compatibility for the authenticated read contract, no UI changes."""
from contextlib import closing
from datetime import date
import pytest
from app.services.recommendation_repository import open_db
from app.services.local_identity import create_account, login


def test_legacy_snapshot_reading_and_authorization(tmp_path,monkeypatch):
    monkeypatch.setenv('KINI_DB_BACKEND','sqlite')
    monkeypatch.setenv('KINI_DB_PATH',str(tmp_path/'reports.sqlite3'))
    with closing(open_db(seed_demo=False)) as db:
        db.execute("INSERT INTO households(id,name) VALUES (1,'synthetic A'),(2,'synthetic B')")
        db.execute("INSERT INTO members(id,household_id,name,age) VALUES (11,1,'synthetic member',30)")
        db.execute("INSERT INTO recipes(id,name,servings) VALUES (501,'synthetic legacy recipe',2)")
        meal=db.execute("INSERT INTO meal_sessions(household_id,meal_type) VALUES (1,'dinner')").lastrowid
        rid=db.execute("INSERT INTO meal_records(session_id,recipe_id,eaten_at) VALUES (?,501,'2026-11-26T12:00:00')",(meal,)).lastrowid
        item=db.execute('INSERT INTO meal_record_items(record_id,member_id,servings) VALUES (?,11,0.5)',(rid,)).lastrowid
        db.executemany('INSERT INTO nutrition_intakes VALUES (?,?,?)',[(item,n,v) for n,v in [('energy_kcal',50),('protein_g',5),('carbohydrate_g',0),('fat_g',0),('sodium_mg',0)]])
        create_account(db,'report-test','synthetic-password',1); db.commit()
        token=login(db,'report-test','synthetic-password',1); db.commit()
    from app.main import app
    client=app.test_client(); auth={'Authorization':'Bearer '+token}
    path='/api/reports/nutrition?start_date=2026-11-26&end_date=2026-11-26'
    assert client.get(path).status_code==401
    assert client.get(path+'&household_id=2',headers=auth).status_code==403
    report=client.get(path,headers=auth)
    assert report.status_code==200 and report.json['nutrition_totals']['energy_kcal']==50
    assert report.json['total_servings']==0.5 and report.json['data_quality']=='recorded'
    personal=client.get(path+'&member_id=11',headers=auth)
    assert personal.status_code==200 and personal.json['recorded_regular_meal_count']==1
    detail=client.get(f'/api/meal-records/{rid}',headers=auth).json
    assert detail['recipe_name_source']=='current_catalog'
    feedback_path = f'/api/meal-records/{rid}/feedback'
    evaluation = {'taste': 'good', 'salt': None, 'difficulty': None}
    assert client.post(feedback_path, json=evaluation, headers=auth).status_code == 200
    with closing(open_db(seed_demo=False)) as db, db:
        assert db.execute('SELECT COUNT(*) FROM meal_records').fetchone()[0]==1
        db.execute('ALTER TABLE meal_account_feedback RENAME TO meal_feedback')
    assert client.get(feedback_path, headers=auth).json == {'feedback': evaluation}


@pytest.mark.parametrize('value',[None,'bad date','9999-12-31T23:59:59-12:00'])
def test_invalid_legacy_timestamps_are_not_guessed(value):
    from app.services.meal_reporting import eaten_time
    assert eaten_time(value) is None


def test_personal_report_counts_logged_regular_meal_slots_in_kst(tmp_path, monkeypatch):
    from app.services.meal_reporting import nutrition_report

    monkeypatch.setenv('KINI_DB_BACKEND', 'sqlite')
    with closing(open_db(tmp_path / 'meal-slots.sqlite3', seed_demo=False)) as db, db:
        db.execute("INSERT INTO households(id,name) VALUES (1,'synthetic family')")
        db.execute("INSERT INTO members(id,household_id,name,age) VALUES (11,1,'first',30),(12,1,'second',30)")
        db.execute("INSERT INTO recipes(id,name,servings) VALUES (501,'synthetic recipe',1)")
        for kind, timestamp, member, servings, energy in [
            ('dinner', '2026-11-25T16:00:00Z', 11, 1, 100),
            ('dinner', '2026-11-26T18:00:00+09:00', 11, 1, 100),
            ('breakfast', '2026-11-26T08:00:00+09:00', 11, 1, 100),
            ('lunch', '2026-11-26T12:00:00+09:00', 11, 0, 0),
            ('snack', '2026-11-26T16:00:00+09:00', 11, 1, 25),
            ('dinner', '2026-11-27T18:00:00+09:00', 11, 1, 100),
            ('lunch', '2026-11-27T12:00:00+09:00', 12, 1, 100),
        ]:
            meal = db.execute('INSERT INTO meal_sessions(household_id,meal_type) VALUES (1,?)', (kind,)).lastrowid
            record = db.execute('INSERT INTO meal_records(session_id,recipe_id,eaten_at) VALUES (?,501,?)',
                                (meal, timestamp)).lastrowid
            item = db.execute('INSERT INTO meal_record_items(record_id,member_id,servings) VALUES (?,?,?)',
                              (record, member, servings)).lastrowid
            db.execute("INSERT INTO nutrition_intakes VALUES (?,'energy_kcal',?)", (item, energy))

        report = nutrition_report(db, 1, date(2026, 11, 26), date(2026, 11, 27), member_id=11)
        assert report['recorded_regular_meal_count'] == 3
        assert report['meal_record_count'] == 6
        assert report['nutrition_totals']['energy_kcal'] == 425


def test_family_nutrition_balance_uses_recorded_meals_and_member_limits():
    from app.services.meal_reporting import _balance

    targets = {'energy_kcal': 250, 'protein_g': 60, 'sodium_mg': 2000}
    meals = [
        {'meal_date': day, 'meal_type': kind, 'items': [{'servings': 1, 'nutrition': {
            'energy_kcal': 100, 'protein_g': 10, 'carbohydrate_g': 10, 'fat_g': 3, 'sodium_mg': sodium,
        }}]}
        for day, kind, sodium in [
            ('2026-11-25', 'dinner', 650),
            ('2026-11-26', 'breakfast', 100),
            ('2026-11-26', 'lunch', 100),
            ('2026-11-26', 'dinner', 100),
        ]
    ]
    partial, complete_days = _balance(meals[:1], targets, [600])
    assert complete_days == 0
    assert partial['protein_g'] == 'partial' and partial['sodium_mg'] == 'caution'

    complete, complete_days = _balance(meals, targets, [600])
    assert complete_days == 1
    assert complete == {'energy_kcal': 'met', 'protein_g': 'below', 'carbohydrate_g': 'no_target',
                        'fat_g': 'no_target', 'sodium_mg': 'caution', 'fiber_g': 'unavailable'}

    ranges = {'carbohydrate_g': {'min': 30, 'max': 40}, 'fat_g': {'min': 4, 'max': 8}}
    partial, _ = _balance(meals[:1], targets, [600], target_ranges=ranges)
    assert partial['carbohydrate_g'] == partial['fat_g'] == 'partial'
    complete, _ = _balance(meals, targets, [600], target_ranges=ranges)
    assert complete['carbohydrate_g'] == 'within_range'
    assert complete['fat_g'] == 'above_range'
    ranges['carbohydrate_g']['min'] = 31
    complete, _ = _balance(meals, targets, [600], target_ranges=ranges)
    assert complete['carbohydrate_g'] == 'below_range'
    meals[-1]['items'][0]['nutrition']['carbohydrate_g'] = None
    complete, _ = _balance(meals, targets, [600], target_ranges=ranges)
    assert complete['carbohydrate_g'] == 'partial'
