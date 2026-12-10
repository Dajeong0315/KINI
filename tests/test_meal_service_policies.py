"""Explicit rollout policies and draft/after-hours boundary regression."""
from datetime import datetime

from app.services import lg_kini_reminders as service
from modules.meal_record.meal_reminders import (
    KST, MealKey, InMemoryReminderStore, evaluate_household, list_active, respond,
)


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
    monkeypatch.setattr(service,'ReminderStore',lambda *a,**kw:None)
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
