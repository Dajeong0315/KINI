from datetime import datetime,timezone,timedelta
from copy import deepcopy

import pytest
from app.services.feature_consents import state,decision,VERSIONS
from app.services.verified_nutrition_recalc import consumed_amount
from app.services.lg_kini_cooking_review import NUTRITION_POLICY


def test_one_time_grant_is_valid_until_calendar_anniversary_not_every_session():
    now=datetime(2024,2,29,12,tzinfo=timezone.utc)
    value=decision('voice_reminders',True,now=now)
    account={'settings':{'feature_consents':{'voice_reminders':value}}}
    assert value['expires_at']=='2025-02-28T12:00:00+00:00'
    assert state(account,'voice_reminders',now=now+timedelta(days=200))['granted'] is True
    expired=state(account,'voice_reminders',now=datetime(2025,2,28,12,tzinfo=timezone.utc))
    assert expired['granted'] is False and expired['renewal_required'] is True
    assert state(account,'report_ai',now=now)['granted'] is False


def test_withdrawal_and_policy_version_change_stop_use_without_renewing_silently():
    now=datetime(2026,12,10,tzinfo=timezone.utc)
    grant=decision('report_ai',True,now=now)
    account={'settings':{'feature_consents':{'report_ai':grant}}}
    assert state(account,'report_ai',now=now)['granted'] is True
    changed=deepcopy(account);changed['settings']['feature_consents']['report_ai']['version']='older'
    assert state(changed,'report_ai',now=now)['renewal_required'] is True
    account['settings']['feature_consents']['report_ai']=decision('report_ai',False,now=now)
    assert state(account,'report_ai',now=now)['granted'] is False
    for value in ('true',1,None):
        with pytest.raises(ValueError):decision('report_ai',value,now=now)


def test_profile_servings_use_recorded_allocation_and_reviewed_g_per_serving():
    item={'quantity_type':'servings','quantity':1.2,'estimate':{'policy_version':NUTRITION_POLICY,'weight':1.2}}
    reference={'amount_source':'profile_servings','unit':'g','per_serving_amount':200}
    assert consumed_amount(item,reference)==240
    # A smaller cooked amount or declared leftovers can allocate less than the habitual profile.
    assert consumed_amount({**item,'quantity':0.8},reference)==160
    assert consumed_amount(item,{**reference,'unit':'ml'}) is None
    assert consumed_amount(item,{**reference,'per_serving_amount':None}) is None
    assert consumed_amount({**item,'estimate':{}},reference) is None
