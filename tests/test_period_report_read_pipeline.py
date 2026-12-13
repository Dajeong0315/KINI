"""A report may pipeline independent reads without changing household scope."""
from types import SimpleNamespace
import pytest
from app.services.lg_kini_period_reports import ReportSource

ACCOUNT='00000000-0000-4000-8000-000000000001'
MEMBER='00000000-0000-4000-8000-000000000002'
OTHER='00000000-0000-4000-8000-000000000003'
PERSON={'id':MEMBER,'account_id':ACCOUNT,'profile':'{}','preferences':'{}','nutrition_targets':'{}','allergies':'[]'}

class Cursor:
    def __init__(self, rows): self.rows=rows
    def __iter__(self): return iter(self.rows)
    def fetchone(self): return self.rows[0] if self.rows else None

class LegacyDB:
    def __init__(self): self.executed=[]
    def execute(self,sql,args):
        self.executed.append((sql,args))
        return Cursor([PERSON] if args[-1] != OTHER else [])

class BatchDB(LegacyDB):
    def __init__(self, available=True): super().__init__();self.batches=[];self.available=available
    def read_batch(self, statements):
        self.batches.append(statements)
        return [Cursor([PERSON] if statements[0][1][-1]!=OTHER else []),Cursor([{'available':self.available}])]

@pytest.mark.parametrize('available',[True,False])
def test_member_read_batches_availability_once_per_report(monkeypatch,available):
    db=BatchDB(available)
    source=ReportSource(SimpleNamespace(account_id=ACCOUNT,db=db,meals=lambda *args: []))
    people=source.members(ACCOUNT,MEMBER)
    assert len(db.batches)==1 and len(db.batches[0])==2 and not db.executed
    assert db.batches[0][0][1]==(ACCOUNT,MEMBER)
    assert people==ReportSource(SimpleNamespace(account_id=ACCOUNT,db=LegacyDB())).members(ACCOUNT,MEMBER)
    observed=[]
    from app.services import lg_kini_catalog_meals
    monkeypatch.setattr(lg_kini_catalog_meals,'external_records',lambda *args,**kwargs: observed.append(kwargs['available']) or [])
    monkeypatch.setattr('app.services.lg_kini_period_reports.preload_legacy_estimates',lambda *args: None)
    assert source.meals(ACCOUNT,'2026-01-01','2026-01-07',[MEMBER])==[]
    assert observed==[available]
    assert len(db.batches)==1


def test_sqlite_fallback_retains_dynamic_availability(monkeypatch):
    source=ReportSource(SimpleNamespace(account_id=ACCOUNT,db=LegacyDB(),meals=lambda *args: []))
    source.members(ACCOUNT,MEMBER)
    assert source.external_available is None
    from app.services import lg_kini_catalog_meals
    received=[]
    monkeypatch.setattr(lg_kini_catalog_meals,'external_records',lambda *args,**kwargs: received.append(kwargs['available']) or [])
    monkeypatch.setattr('app.services.lg_kini_period_reports.preload_legacy_estimates',lambda *args: None)
    source.meals(ACCOUNT,'2026-01-01','2026-01-07',[MEMBER])
    assert received==[None]


def test_scope_and_missing_member_rejected_before_data_can_escape():
    db=BatchDB();source=ReportSource(SimpleNamespace(account_id=ACCOUNT,db=db))
    with pytest.raises(PermissionError):source.members(OTHER,MEMBER)
    assert not db.batches
    with pytest.raises(PermissionError):source.members(ACCOUNT,OTHER)
    assert db.batches[0][0][1]==(ACCOUNT,OTHER)
    other_source=ReportSource(SimpleNamespace(account_id=ACCOUNT,db=db))
    assert other_source.external_available is None
