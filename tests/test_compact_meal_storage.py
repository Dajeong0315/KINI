from uuid import uuid4
import pytest
from app.services.meal_storage import stored_items,items_json
from app.services.private_ids import private_id,new_private_id


def test_compact_storage_preserves_zero_unknown_and_personal_consumption(monkeypatch):
    item={'name':'식사','quantity':0.8,'recipe_ref':{'id':'recipe'},
          'nutrition':{'energy_kcal':{'amount':0,'status':'calculated'}},
          'additional_nutrition':{'fiber_g':{'amount':2,'status':'calculated'}},
          'ingredients':[{'name':'새우','ingredient_id':'shrimp','unit':'개',
                          'quantity_g':80,'consumed_quantity_g':60}]}
    stored=stored_items([item])[0]
    assert len(stored)==7 and len(stored['nutrition'])==7
    assert stored['nutrition']['energy_kcal']=={'amount':0,'status':'calculated'}
    assert stored['nutrition']['fiber_g']=={'amount':2,'status':'calculated'}
    assert stored['nutrition']['sodium_mg']=={'amount':None,'status':'UNKNOWN'}
    assert stored['ingredients']==[{'name':'새우','ingredient_id':'shrimp','unit':'g',
                                   'allocated_quantity':80,'consumed_quantity':60}]
    assert stored['recipe_id']=='recipe'
    monkeypatch.setenv('KINI_PRIVATE_STORAGE_VERSION','compact_v1')
    assert 'quantity_type' not in items_json([item])


def test_explicit_unknown_consumption_is_not_replaced_with_allocation():
    stored=stored_items([{'name':'식사','quantity':1,'ingredients':[
        {'name':'재료','allocated_quantity':50,'consumed_quantity':None,'unit':'g'}]}])[0]
    assert stored['ingredients'][0]['consumed_quantity'] is None


@pytest.mark.parametrize('value',['H000001','M000001','ME001000','SR000100','MS000010'])
def test_short_and_existing_identifiers(value):
    assert private_id(value)==value
    old=str(uuid4());assert private_id(old)==old


@pytest.mark.parametrize('value',['H1','M0000001','H000001 extra','../../accounts'])
def test_invalid_identifiers_are_rejected(value):
    with pytest.raises(ValueError):private_id(value)


def test_legacy_storage_does_not_require_new_database_function(monkeypatch):
    monkeypatch.delenv('KINI_PRIVATE_STORAGE_VERSION',raising=False)
    assert len(new_private_id(None,'ME'))==36
    with pytest.raises(ValueError):new_private_id(None,'INVALID')


@pytest.mark.parametrize('compact,actual,valid',[(True,'text',True),(True,'uuid',False),(False,'uuid',True),(False,'text',True)])
def test_startup_gate_requires_the_selected_identity_schema(monkeypatch,compact,actual,valid):
    from scripts.ops.check_server_db import check_lg_kini
    columns=[('kini_private',table,'id',actual) for table in ['accounts','members','meals']]
    columns += [('kini_private','members','profile','jsonb'),('kini_private','meals','items','jsonb'),
                ('public','ingredients','storage_type','text'),('public','recipes','cooking','jsonb')]
    class Result:
        def __init__(self,rows):self.rows=rows
        def fetchone(self):return self.rows[0]
        def __iter__(self):return iter(self.rows)
    class Db:
        def __enter__(self):return self
        def __exit__(self,*args):pass
        def rollback(self):pass
        def execute(self,query,args=None):
            if isinstance(query,str) and query.startswith('SELECT rolsuper'):return Result([(False,False)])
            if isinstance(query,str) and 'information_schema.columns' in query:return Result(columns)
            return Result([(False,)])
    monkeypatch.setenv('KINI_DB_BACKEND','postgres');monkeypatch.setenv('KINI_SEED_DEMO','0')
    monkeypatch.setenv('KINI_DATABASE_URL','host=rgmtyjsmojsfqzdzawvu.example sslmode=verify-full sslrootcert=test-ca.pem')
    if compact:monkeypatch.setenv('KINI_PRIVATE_STORAGE_VERSION','compact_v1')
    else:monkeypatch.delenv('KINI_PRIVATE_STORAGE_VERSION',raising=False)
    monkeypatch.setattr('psycopg.connect',lambda *args,**kwargs:Db())
    if valid:assert check_lg_kini()['status']=='ok'
    else:
        with pytest.raises(RuntimeError,match='schema_contract_mismatch'):check_lg_kini()


def test_compact_recipe_link_keeps_consumption_and_feedback_memory():
    from datetime import date
    from types import SimpleNamespace
    from app.services.lg_kini_repository import weekly_memory,recipe_key
    from app.services.lg_kini_recommendations import reference
    recipe={'id':'recipe:one','release_id':'release','version':1,'catalog_source':'10000recipe'}
    item={'name':'식사','quantity':0.8,'recipe_id':'recipe:one','ingredients':[{'name':'브로콜리'}]}
    class Repo:
        # The fixture exercises in-memory recipe links without a PostgreSQL analysis cache.
        db = SimpleNamespace(is_postgres=False)
        def meals(self,*args):return [{'id':'ME000001','member_id':'M000001','meal_date':'2026-12-04',
            'meal_slot':'dinner','status':'confirmed','items':[item],'feedback':{'taste':'good'}}]
        def recipes(self,ids):
            assert ids==['recipe:one']
            return [recipe]
    memory=weekly_memory(Repo(),[{'id':'M000001','targets':{},'preferences':[]}],today=date(2026,12,10))
    key=recipe_key(reference(recipe))
    assert memory['recipe_counts'][key]==1
    assert memory['recent_recipe_counts'][key]==1
    assert memory['ingredient_counts']['브로콜리']==1
    assert memory['preference_scores'][key]['points']==2
    assert 'recipe_ref' not in item # Presentation lookup never duplicates stored fields.
