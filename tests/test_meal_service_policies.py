"""Explicit rollout policies and draft/after-hours boundary regression."""
from datetime import datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.services import lg_kini_reminders as service
from modules.meal_record.meal_reminders import (
    KST, MealKey, InMemoryReminderStore, evaluate_household, list_active, respond,
)


def test_reminder_listing_batches_member_and_meal_status_without_changing_write_store():
    account, member = str(uuid4()), str(uuid4())
    day = datetime(2026,12,10,12,tzinfo=KST).date()
    calls = []
    rows = []
    for slot, status in (('breakfast','confirmed'), ('lunch','draft'), ('dinner',None)):
        rows.append({'member_id':member,'listing_member_id':member,'listing_meal_status':status,
            'details':{'meal_date':str(day),'meal_slot':slot,'status':'notified','attempt':1,
                'revision':1,'updated_at':'2026-12-10T12:00:00+09:00','next_due_at':None,
                'last_action':None,'resolution':None}})
    def execute(sql, params):
        calls.append((sql,params)); return rows
    repo = SimpleNamespace(account_id=account, db=SimpleNamespace(execute=execute))
    store = service.ListingStore(repo,draft_policy='hold')
    states = store.list_reminders(account,day)
    assert [store.meal_status(s.key) for s in states] == ['recorded','draft','unrecorded']
    assert len(calls) == 1 and calls[0][1] == (str(day),account,str(day))
    assert 'p.account_id=l.account_id' in calls[0][0] and 'm.account_id=l.account_id' in calls[0][0]
    with pytest.raises(PermissionError):
        store.meal_status(MealKey(str(uuid4()),member,day,'lunch'))
    assert service.ReminderStore.meal_status is not service.ListingStore.meal_status


def test_rollout_requires_opt_in_and_defaults_match_user_decision(monkeypatch):
    for key in ('KINI_MEAL_REMINDERS_ENABLED','KINI_REMINDER_DRAFT_POLICY',
                'KINI_REMINDER_AFTER_HOURS','KINI_REMINDER_PRESENTATION'):
        monkeypatch.delenv(key,raising=False)
    assert service.configuration() is None
    monkeypatch.setenv('KINI_MEAL_REMINDERS_ENABLED','1')
    assert service.configuration()=={'draft':'hold','after_hours':'hide'}
    monkeypatch.setenv('KINI_REMINDER_AFTER_HOURS','unexpected')
    assert service.configuration() is None


def test_after_hours_hides_existing_notifications_without_resolving(monkeypatch):
    class Repo: account_id='synthetic'
    calls=[]
    monkeypatch.setattr(service,'ListingStore',lambda *a,**kw:None)
    monkeypatch.setattr(service,'list_active',lambda *a,**kw:calls.append(kw['now']) or [])
    config={'draft':'hold','after_hours':'hide'}
    service.active(Repo(),config,now=datetime(2026,12,9,21,0,0,tzinfo=KST))
    assert len(calls)==1
    service.active(Repo(),config,now=datetime(2026,12,9,21,0,1,tzinfo=KST))
    assert len(calls)==1


def test_existing_reminder_is_hidden_and_unchanged_during_draft_then_closes_on_confirm():
    store=InMemoryReminderStore();store.add_member('home','person')
    now=datetime(2026,12,9,13,0,tzinfo=KST)
    result=evaluate_household(store,'home',now=now)
    key=MealKey('home','person',now.date(),'lunch')
    assert len(result.intents)==2
    before=store.get_reminder(key)
    store._meals[key]='draft'
    value=evaluate_household(store,'home',now=now)
    assert next(d for d in value.decisions if d.key==key).reason=='draft_in_progress'
    assert all(i.key!=key for i in list_active(store,'home',now=now))
    assert respond(store,key,'not_eaten',attempt=1,now=now).reason=='draft_in_progress'
    assert store.get_reminder(key)==before
    store.record_meal('home','person','lunch',now)
    evaluate_household(store,'home',now=now)
    assert store.get_reminder(key).resolution=='recorded'
