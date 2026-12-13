"""Real local PostgreSQL catalog external-meal contract, rolled back per case.

Set KINI_FROZEN_PG_TEST_CONFIG to the ignored protected scratch config.
No production host, provider call, or persistent business-row write is allowed.
PostgreSQL sequences can advance even when the test transaction rolls back.
"""
from copy import deepcopy
from datetime import date
import json
import os
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit
from uuid import uuid4

import pytest
from app.services import lg_kini_catalog_meals as service
from app.services.lg_kini_repository import Repository, WEEK_NUTRIENTS
from app.services.postgres_repository import PostgresConnection, hybrid_row
from app.services.private_deletion import DeletionError, remove_personal_meal


@pytest.fixture(params=['admin','app'])
def pg(request,monkeypatch):
    psycopg=pytest.importorskip('psycopg')
    location=os.getenv('KINI_FROZEN_PG_TEST_CONFIG')
    if not location:pytest.skip('Named local frozen PostgreSQL not configured')
    cfg=json.loads(Path(location).read_text(encoding='utf-8'))
    url=cfg['url' if request.param=='admin' else 'app_url']
    parsed=urlsplit(url)
    if parsed.hostname!='127.0.0.1' or parsed.port!=55434 or parsed.path!='/kini_frozen':
        pytest.fail('Only 127.0.0.1:55434/kini_frozen is allowed')
    monkeypatch.setenv('KINI_PRIVATE_STORAGE_VERSION','compact_v2')
    monkeypatch.setenv('KINI_USE_OPENAI','0')
    raw=psycopg.connect(url,row_factory=hybrid_row,options='-c search_path=kini_private,public,sources,pg_catalog')
    db=PostgresConnection(raw)
    account=cfg['test_accounts'][0]['account_id'];other=cfg['test_accounts'][1]['account_id']
    if request.param=='app':
        role=raw.execute('SELECT rolsuper,rolbypassrls FROM pg_roles WHERE rolname=current_user').fetchone()
        assert role['rolsuper'] is False and role['rolbypassrls'] is False
    db.set_lg_scope(account_id=account)
    members=[str(r['id']) for r in db.execute('SELECT id FROM kini_private.members WHERE account_id=? ORDER BY id',(account,))]
    assert len(members)>=2
    # Parent copied H2 identities are read only as fixture references; no scope bypass in app tests.
    admin_url=cfg['url'];admin_parsed=urlsplit(admin_url)
    assert admin_parsed.hostname=='127.0.0.1' and admin_parsed.port==55434 and admin_parsed.path=='/kini_frozen'
    with psycopg.connect(admin_url,row_factory=hybrid_row) as fixture_admin:
        fixture_admin.read_only=True
        foreign=str(fixture_admin.execute('SELECT id FROM kini_private.members WHERE account_id=%s ORDER BY id LIMIT 1',(other,)).fetchone()['id'])
    try:
        yield SimpleNamespace(db=db,raw=raw,account=account,other=other,members=members,foreign=foreign,role=request.param)
    finally:
        raw.rollback();raw.close()


def body(pg,**changes):
    value={'request_id':str(uuid4()),'menu_name':'격리 외식 검사','meal_date':date(2001,1,2),
           'meal_slot':'dinner','participant_ids':pg.members[:2],'input_method':'text',
           'servings':[{'member_id':pg.members[0],'quantity':1.0},{'member_id':pg.members[1],'quantity':2.0}]}
    value.update(changes)
    return service.ExternalMealInput.model_validate(value)


def counts(pg):
    return {table:pg.db.execute('SELECT count(*) AS n FROM kini_private.'+table+' WHERE account_id=?',(pg.account,)).fetchone()['n']
            for table in ['external_meals','external_meal_members','meals','operation_logs']}


def save(pg,value):
    # A savepoint models the API transaction; errors cannot leave a partial EM/ME set.
    with pg.raw.transaction():
        return service.save_external_meal(pg.db,pg.account,value)


def linked(pg,external_id):
    return [dict(r) for r in pg.db.execute("SELECT em.member_id,em.intake,m.id,m.items,m.meal_session_id,m.save_request_key FROM kini_private.external_meal_members em JOIN kini_private.meals m ON m.account_id=em.account_id AND m.member_id=em.member_id AND m.id=em.intake->>'meal_record_id' WHERE em.account_id=? AND em.meal_id=? ORDER BY em.member_id",(pg.account,external_id))]


def test_no_food_uses_direct_servings_unknown_nutrition_and_stable_replay(pg):
    before=counts(pg);value=body(pg)
    created,status=save(pg,value)
    assert status==201 and created['record_id'].startswith('EM')
    rows=linked(pg,created['record_id']);assert len(rows)==2
    assert all(set(r['intake'])=={'meal_record_id','source'} for r in rows)
    assert [r['items'][0]['quantity'] for r in rows]==[1.0,2.0]
    assert all(all(fact=={'amount':None,'status':'UNKNOWN'} for fact in r['items'][0]['nutrition'].values()) for r in rows)
    assert len({r['meal_session_id'] for r in rows})==len({r['save_request_key'] for r in rows})==1
    after=counts(pg)
    assert after['external_meals']==before['external_meals']+1
    assert after['external_meal_members']==before['external_meal_members']+2
    assert after['meals']==before['meals']+2
    replay,replayed_status=save(pg,value)
    assert replayed_status==200 and replay==created and counts(pg)==after
    changed=value.model_copy(update={'menu_name':'다른 외식 검사'})
    with pytest.raises(service.CatalogMealError) as error:save(pg,changed)
    assert error.value.status==409 and counts(pg)==after
    assert created['record_id'] not in {r['record_id'] for r in service.external_records(pg.db,pg.account)}
    detail=service.external_records(pg.db,pg.account,record_id=created['record_id'])
    assert len(detail)==1 and [r['servings'] for r in sorted(detail[0]['items'],key=lambda x:x['member_id'])]==[1.0,2.0]


@pytest.mark.parametrize('supplied_servings',[False,True])
def test_known_food_preserves_grams_and_does_not_guess_servings(pg,supplied_servings):
    foods=[food for food in service.food_options(pg.db,'돈까스') if food['basis_unit']=='g']
    assert foods,'Expected published source fixture food'
    food=foods[0];member=pg.members[0]
    value=body(pg,menu_name=food['name'],participant_ids=[member],
        food_ref={'release_id':food['release_id'],'food_id':food['food_id']},
        portions=[{'member_id':member,'amount':200,'unit':'g','source':'user_entered'}],
        servings=[{'member_id':member,'quantity':1.5}] if supplied_servings else [])
    created,status=save(pg,value);assert status==201
    row=linked(pg,created['record_id'])[0];item=row['items'][0]
    assert item['quantity']==(1.5 if supplied_servings else None)
    assert item['ingredients']==[{'ingredient_id':None,'name':food['name'],'unit':'g',
                                  'allocated_quantity':200,'consumed_quantity':200}]
    expected=service.calculate_intake(food,200,'user_entered')['nutrition']
    for nutrient in WEEK_NUTRIENTS:
        fact=item['nutrition'][nutrient]
        assert fact['amount']==expected.get(nutrient)
        assert fact['status']==('calculated' if expected.get(nutrient) is not None else 'UNKNOWN')
    detail=service.external_records(pg.db,pg.account,record_id=created['record_id'])[0]
    assert detail['nutrition_totals']['energy_kcal']==expected['energy_kcal']


def test_existing_slot_rolls_back_new_parent_and_earlier_member_insert(pg):
    first=body(pg,participant_ids=[pg.members[1]],servings=[{'member_id':pg.members[1],'quantity':1.0}])
    save(pg,first);before=counts(pg)
    with pytest.raises(service.CatalogMealError) as error:save(pg,body(pg))
    assert error.value.status==409
    assert counts(pg)==before
    assert pg.db.execute('SELECT count(*) AS n FROM kini_private.meals WHERE account_id=? AND member_id=? AND meal_date=?',(pg.account,pg.members[0],date(2001,1,2))).fetchone()['n']==0


def test_foreign_member_and_missing_amount_are_rejected_without_rows(pg):
    before=counts(pg)
    foreign=body(pg,participant_ids=[pg.foreign],servings=[{'member_id':pg.foreign,'quantity':1.0}])
    with pytest.raises(service.CatalogMealError) as error:save(pg,foreign)
    assert error.value.status==403 and counts(pg)==before
    with pytest.raises(service.CatalogMealError):save(pg,body(pg,servings=[]))
    assert counts(pg)==before


def test_deleting_linked_personal_meals_never_resurrects_external_meal_or_request(pg):
    value=body(pg);created,_=save(pg,value);external_id=created['record_id']
    rows=linked(pg,external_id)
    repo=Repository(pg.db,pg.account)
    first=dict(pg.db.execute('SELECT * FROM kini_private.meals WHERE account_id=? AND id=?',(pg.account,rows[0]['id'])).fetchone())
    with pg.raw.transaction():remove_personal_meal(repo,first,offer=False)
    assert pg.db.execute('SELECT count(*) AS n FROM kini_private.external_meal_members WHERE account_id=? AND meal_id=?',(pg.account,external_id)).fetchone()['n']==1
    assert external_id not in {r['record_id'] for r in service.external_records(pg.db,pg.account)}
    detail=service.external_records(pg.db,pg.account,record_id=external_id)
    assert len(detail)==1 and len(detail[0]['participants'])==1
    assert detail[0]['participants'][0]['member_id']==rows[1]['member_id']
    with pytest.raises(DeletionError):save(pg,value)
    second=dict(pg.db.execute('SELECT * FROM kini_private.meals WHERE account_id=? AND id=?',(pg.account,rows[1]['id'])).fetchone())
    with pg.raw.transaction():remove_personal_meal(repo,second,offer=False)
    assert service.external_records(pg.db,pg.account,record_id=external_id)==[]
    assert pg.db.execute('SELECT count(*) AS n FROM kini_private.external_meals WHERE account_id=? AND id=?',(pg.account,external_id)).fetchone()['n']==0
    with pytest.raises(DeletionError):save(pg,value)



def test_new_execution_audit_policy_allows_own_linked_recommendation_only(pg):
    from psycopg.types.json import Jsonb
    import psycopg
    rec=pg.db.execute('SELECT id FROM kini_private.recommendations WHERE account_id=? ORDER BY id LIMIT 1',(pg.account,)).fetchone()['id']
    with pg.raw.transaction():
        event=pg.db.execute("INSERT INTO kini_private.operation_logs(account_id,category,event_name,dedupe_key,status,details) VALUES (?,'ai','recommendation_execution',?,'success',?::jsonb) RETURNING id",
            (pg.account,'recommendation_execution:'+str(rec),Jsonb({'recommendation_id':str(rec)}))).fetchone()['id']
        assert pg.db.execute('SELECT id FROM kini_private.operation_logs WHERE account_id=? AND id=?',(pg.account,event)).fetchone()
    if pg.role!='app':return
    for category,event_name,dedupe,details in [
        ('ai','recommendation_execution','wrong-dedupe',{'recommendation_id':str(rec)}),
        ('migration','recommendation_execution_migrated','scratch-migration',{'recommendation_id':str(rec)}),
        ('workflow','unreviewed_other_workflow','unreviewed',{'record_id':'EM999999'}),
    ]:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            with pg.raw.transaction():
                pg.db.execute('INSERT INTO kini_private.operation_logs(account_id,category,event_name,dedupe_key,status,details) VALUES (?,?,?,?,?,?::jsonb)',
                    (pg.account,category,event_name,dedupe,'success',Jsonb(details)))
    assert pg.db.execute('SELECT count(*) AS n FROM kini_private.operation_logs WHERE account_id=?',(pg.other,)).fetchone()['n']==0


def test_compact_helpers_are_not_public_and_app_can_execute(pg):
    values=pg.db.execute("SELECT has_function_privilege('kini_app',p.oid,'EXECUTE') AS app_allowed,NOT EXISTS(SELECT 1 FROM aclexplode(coalesce(p.proacl,acldefault('f',p.proowner))) a WHERE a.grantee=0 AND a.privilege_type='EXECUTE') AS no_public FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace WHERE n.nspname='kini_private' AND left(p.proname,8)='compact_'").fetchall()
    assert values and all(v['app_allowed'] and v['no_public'] for v in values)
