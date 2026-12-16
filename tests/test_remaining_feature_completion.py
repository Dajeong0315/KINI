from copy import deepcopy
from datetime import date
from uuid import uuid4

import pytest

from app.services import verified_nutrition_recalc as recalc
from app.services.lg_kini_repository import meal_snapshot
from app.services.period_report_ai import RuntimeReportWriter
from app.report import report_data, report_ai


def test_exact_nutrition_reference_completes_only_missing_values(monkeypatch):
    item=meal_snapshot(str(uuid4()),'기록된 음식',1,'servings',{'energy_kcal':100},basis={'source':'stored'})
    original=deepcopy(item)
    monkeypatch.setattr(recalc,'reviewed_reference',lambda *args:({'energy_kcal':999,'sugar_g':0,'protein_g':7}, {'food_id':'exact'}))
    completed=recalc.complete_item(None,item,[])
    assert completed['nutrition']['energy_kcal']==original['nutrition']['energy_kcal']
    assert completed['nutrition']['sugar_g']['amount']==0
    assert completed['nutrition']['protein_g']['amount']==7
    assert item==original
    assert recalc.item_identity(item)==recalc.item_identity(completed)
    assert recalc.item_identity({**item,'quantity':2})!=recalc.item_identity(item)


def test_ambiguous_reference_does_not_select_first_source():
    item={'id':str(uuid4()),'name':'새우','quantity':1}
    repo=type('Repo',(),{'account_id':str(uuid4())})()
    entry={'account_id':repo.account_id,'item_id':item['id'],'identity_sha256':recalc.item_identity(item)}
    assert recalc.reviewed_reference(repo,item,[entry,entry]) is None


def test_outside_dish_is_added_to_same_slot_without_erasing_home_meal():
    def meal(identifier,energy,external=False):
        return {'id':identifier,'member_id':'p','meal_date':'2026-12-01','meal_slot':'lunch',
                'status':'confirmed','catalog_external':external,
                'items':[meal_snapshot(str(uuid4()),identifier,1,'servings',{'energy_kcal':energy},basis={})]}
    outside=meal('outside',50,True)
    values=report_data._views([outside,meal('home',100),outside],'p',date(2026,12,1),date(2026,12,1),'reference')
    value=values[(date(2026,12,1),'lunch')]
    assert value.values['energy_kcal']==150
    assert set(value.menus)=={'home','outside'}
    assert value.values['sugar_g'] is None


def test_report_budget_rejection_becomes_normal_fallback(monkeypatch):
    from app.services.ai.openai_client import OpenAIBudgetExceeded
    monkeypatch.setattr('app.services.period_report_ai.reserve',lambda *args:(_ for _ in ()).throw(OpenAIBudgetExceeded()))
    with pytest.raises(report_ai.ReportAIError):RuntimeReportWriter.reserve(10,10,'synthetic')


def test_known_names_and_direct_identifiers_do_not_reach_report_request(monkeypatch):
    seen=[]
    monkeypatch.setattr(report_ai.OpenAIReportWriter,'write',lambda self,kind,payload,schema,instructions:seen.append(payload) or {})
    RuntimeReportWriter(['홍길동']).write('weekly',{'menus':[{'name':'홍길동님 점심 test@example.com 010-1234-5678'}]}, {},'')
    text=str(seen)
    assert all(value not in text for value in ('홍길동','test@example.com','010-1234-5678'))


def test_reviewed_source_must_keep_exact_form_basis_and_unit():
    item={'id':str(uuid4()),'name':'두부','quantity':1,'quantity_type':'servings'}
    account=str(uuid4());release=str(uuid4())
    reference={'account_id':account,'item_id':item['id'],'identity_sha256':recalc.item_identity(item),
        'source_code':'mfds_food_csv','release_id':release,'food_id':'exact-food','food_name':'두부, 생것',
        'food_category':'두류','basis_amount':100,'unit':'g','consumed_amount':50,
        'reviewed_by':'synthetic-reviewer','reviewed_at':'2026-12-10'}
    row={'external_id':'exact-food','release_id':release,'name':'두부, 생것','category':'두류',
         'source_code':'mfds_food_csv','basis_amount':100,'basis_unit':'g','energy_kcal':80,'sugar_g':0,'nutrition':{}}
    class DB:
        def execute(self,query,params):
            assert "s.rights_status='approved'" in query and "r.status='published'" in query
            assert params==(release,'exact-food','mfds_food_csv')
            return type('Result',(),{'fetchone':lambda self:row})()
    repo=type('Repo',(),{'account_id':account,'db':DB()})()
    assert recalc.reviewed_reference(repo,item,[reference])[0]['energy_kcal']==40
    assert recalc.reviewed_reference(repo,item,[reference])[0]['sugar_g']==0
    for key,value in [('unit','ml'),('basis_amount',1),('food_category','가공식품'),('food_name','튀긴 두부')]:
        assert recalc.reviewed_reference(repo,item,[{**reference,key:value}]) is None
    row['nutrition']['basis_estimate']='100ml_as_100g'
    assert recalc.reviewed_reference(repo,item,[reference]) is None
