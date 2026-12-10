from datetime import datetime
from uuid import uuid4

import pytest

from app.services import meal_reminder_voice as voice
from modules.meal_record.meal_reminders import KST, ReminderState, MealKey


@pytest.mark.parametrize('text,action',[
    ('기록할게요.','record'),('나중에','later'),('삼십 분 뒤에','later'),
    ('안 먹었어요','not_eaten'),('이번 알림 그만','decline'),
    ('안 먹었냐고 물었어',None),('나중에 말고 지금',None),('응',None),('밥 먹었어',None),
])
def test_only_explicit_controls_are_recognized(text,action):
    assert voice.action_from(text)==action


def test_claim_is_single_use_for_same_attempt_and_keeps_transcript_out(monkeypatch):
    account,member=str(uuid4()),str(uuid4())
    now=datetime(2026,12,10,13,tzinfo=KST)
    key=MealKey(account,member,now.date(),'lunch')
    state=ReminderState(key,'notified',1,1,now)
    data={'member_id':member,'meal_date':str(now.date()),'meal_slot':'lunch','attempt':1}
    class DB:
        used=False
        def execute(self,sql,args):
            assert 'voice_delivery' in sql and 'account_id=?' in sql
            assert 'transcript' not in args[0]
            count=0 if self.used else 1;self.used=True
            return type('Result',(),{'rowcount':count})()
    repo=type('Repo',(),{'account_id':account,'db':DB(),'members':lambda self,ids:[]})()
    monkeypatch.setattr(voice,'active',lambda *a,**kw:[data])
    monkeypatch.setattr(voice.ReminderStore,'get_reminder',lambda *a:state)
    assert voice.claim(repo,{'draft':'hold'},data,now=now)['attempt']==1
    assert voice.claim(repo,{'draft':'hold'},data,now=now) is None
    with pytest.raises(ValueError):
        voice.claim(repo,{'draft':'hold'},data,now=now.replace(hour=22))
