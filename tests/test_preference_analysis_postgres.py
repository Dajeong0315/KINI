"""Opt-in real PostgreSQL, restricted to the marked disposable local database."""
from contextlib import contextmanager
from datetime import date
import json
import os
from pathlib import Path

import pytest

from app.services import preference_analysis as pa
from app.services.lg_kini_repository import Repository, weekly_memory, recipe_key
from app.services.lg_kini_recommendations import reference
from app.services.postgres_repository import PostgresConnection

DSN = os.getenv('KINI_TEST_PREF_PG_DSN')
pytestmark = pytest.mark.skipif(not DSN, reason='Explicit disposable preference PostgreSQL required')
RECIPE = {'id': '10000recipe:1', 'release_id': '00000000-0000-0000-0000-000000000001',
          'version': '7', 'catalog_source': '10000recipe'}
CONSENTS = [{'purpose': 'ai_processing', 'decision': 'granted', 'decided_at': '2026-11-01T00:00:00+09:00'}]


class Repo(Repository):
    def recipes(self, **kwargs):
        return [RECIPE]


@pytest.fixture(scope='module')
def schema():
    import psycopg
    from psycopg.conninfo import conninfo_to_dict
    info = conninfo_to_dict(DSN)
    assert info['host'] == '127.0.0.1' and info['dbname'] == 'preference_test'
    with psycopg.connect(DSN) as db:
        assert db.execute("SELECT shobj_description(oid,'pg_database') FROM pg_database WHERE datname=current_database()").fetchone()[0] == 'codex-side:01a271dd:disposable'
        assert db.execute("SELECT to_regnamespace('kini_private')").fetchone()[0] is None
        db.execute('CREATE SCHEMA kini_private')
        db.execute('''CREATE TABLE kini_private.members (
            id text PRIMARY KEY, account_id text NOT NULL, name text DEFAULT '시험',age integer,
            profile jsonb DEFAULT '{}',allergy_status text DEFAULT 'none',allergies jsonb DEFAULT '[]',
            preferences jsonb DEFAULT '{}',nutrition_targets jsonb DEFAULT '{}',consents jsonb DEFAULT '[]',
            updated_at timestamptz DEFAULT '2026-12-01T00:00:00+00:00',
            UNIQUE(account_id,id));
            CREATE TABLE kini_private.meals (
            id text PRIMARY KEY,account_id text,member_id text,meal_date date,meal_slot text,
            status text,revision bigint DEFAULT 1,items jsonb,feedback jsonb DEFAULT '{}',
            confirmed_at timestamptz,created_at timestamptz,
            FOREIGN KEY(account_id,member_id) REFERENCES kini_private.members(account_id,id));''')
        db.execute(Path('app/db/preference_analysis_validator.sql').read_text())
        db.execute('''CREATE TABLE kini_private.ai_preference_analysis (
            account_id text NOT NULL,member_id text PRIMARY KEY,learning_enabled boolean DEFAULT false,
            analysis jsonb NOT NULL DEFAULT '{}',status text NOT NULL DEFAULT 'disabled',source_hash text,
            revision bigint NOT NULL DEFAULT 0,updated_at timestamptz DEFAULT now(),
            FOREIGN KEY(account_id,member_id) REFERENCES kini_private.members(account_id,id),
            CHECK(kini_private.member_ai_preference_valid(analysis)),
            CHECK((learning_enabled AND status IN ('pending','ready','failed')) OR (NOT learning_enabled AND status='disabled')),
            CHECK(status<>'ready' OR (analysis<>'{}' AND source_hash IS NOT NULL)),
            CHECK(status NOT IN ('pending','failed') OR analysis='{}'),
            CHECK(source_hash IS NULL OR source_hash~'^[0-9a-f]{64}$'));
            CREATE FUNCTION kini_private.pref_guard() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN
            IF TG_OP='UPDATE' AND (NEW.account_id<>OLD.account_id OR NEW.member_id<>OLD.member_id OR NEW.revision<>OLD.revision+1) THEN RAISE EXCEPTION 'guard'; END IF;
            NEW.updated_at:=clock_timestamp(); RETURN NEW; END $$;
            CREATE TRIGGER pref_guard BEFORE INSERT OR UPDATE ON kini_private.ai_preference_analysis FOR EACH ROW EXECUTE FUNCTION kini_private.pref_guard();
            CREATE ROLE pref_test_app NOLOGIN NOSUPERUSER NOBYPASSRLS;
            GRANT USAGE ON SCHEMA kini_private TO pref_test_app;
            GRANT SELECT ON kini_private.members,kini_private.meals TO pref_test_app;
            GRANT SELECT,UPDATE ON kini_private.ai_preference_analysis TO pref_test_app;''')
        for table in ('members','meals','ai_preference_analysis'):
            db.execute(f"ALTER TABLE kini_private.{table} ENABLE ROW LEVEL SECURITY")
            db.execute(f"ALTER TABLE kini_private.{table} FORCE ROW LEVEL SECURITY")
            db.execute(f"CREATE POLICY tenant ON kini_private.{table} TO pref_test_app USING(account_id=current_setting('kini.account_id',true)) WITH CHECK(account_id=current_setting('kini.account_id',true))")
        for account, member, enabled in [('H000001','M000001',True),('H000002','M000005',False)]:
            db.execute('INSERT INTO kini_private.members(id,account_id,consents) VALUES (%s,%s,%s::jsonb)',
                       (member,account,json.dumps(CONSENTS)))
            db.execute('INSERT INTO kini_private.ai_preference_analysis(account_id,member_id,learning_enabled,status) VALUES (%s,%s,%s,%s)',
                       (account,member,enabled,'pending' if enabled else 'disabled'))
        for number, day in [(1,'2026-11-18'),(2,'2026-11-25')]:
            items=[{'recipe_id':RECIPE['id'],'name':'시험 메뉴','quantity':1}]
            db.execute("INSERT INTO kini_private.meals(id,account_id,member_id,meal_date,meal_slot,status,items,confirmed_at,created_at) VALUES (%s,'H000001','M000001',%s,'dinner','confirmed',%s::jsonb,%s,%s)",
                       (f'ME{number:06}',day,json.dumps(items),day+'T10:00:00+00:00',day+'T10:00:00+00:00'))
    return DSN


@pytest.fixture
def repo(schema):
    import psycopg
    from app.services.postgres_repository import hybrid_row
    raw = psycopg.connect(schema, row_factory=hybrid_row)
    raw.execute('SET ROLE pref_test_app')
    db = PostgresConnection(raw); db.set_lg_scope(account_id='H000001')
    try:
        yield Repo(db,'H000001')
    finally:
        raw.rollback(); raw.close()


@pytest.mark.parametrize('kind,prefix,other', [('member_profile', 'M', 'CM'), ('conversation_message', 'CM', 'M')])
def test_evidence_id_formats(repo, kind, prefix, other):
    ref = {'source_type': kind}
    item = dict(feature_type='ingredient', value='synthetic', signal='prefer', confidence='high',
                support_count=1, contradiction_count=0, context={}, evidence_refs=[ref],
                last_observed_at='2026-12-01T00:00:00Z', expires_at='2027-02-01T00:00:00Z')
    payload = dict(schema_version='member-preference-v1', long_term=[item], contextual=[])
    uuid = 'abcdef01-1111-4222-8333-000000000000'
    valid = [prefix + '000001', uuid, uuid.upper()]
    invalid = [other + '000001', prefix + '00001', 'abcdef01-1111-4222-000000000000', uuid[:-1] + 'z']
    for key in valid + invalid:
        ref['source_id'] = key
        result = repo.db.execute('SELECT kini_private.member_ai_preference_valid(?::jsonb) AS valid',
                                 (json.dumps(payload),)).fetchone()
        assert result['valid'] is (key in valid), key


def test_real_refresh_validator_revision_and_idempotent_noop(repo):
    person, = repo.members()
    result = pa.refresh_member(repo,person,today=date(2026,12,3),apply=True)
    assert result['changed']
    first=repo.db.execute('SELECT * FROM kini_private.ai_preference_analysis').fetchone()
    assert first['status']=='ready' and first['revision']==1
    assert pa.refresh_member(repo,person,today=date(2026,12,3),apply=True)['unchanged']
    second=repo.db.execute('SELECT * FROM kini_private.ai_preference_analysis').fetchone()
    assert second==first


def test_real_weekly_memory_reads_snapshot_without_doubled_score(repo):
    person,=repo.members(); pa.refresh_member(repo,person,today=date(2026,12,3),apply=True)
    key=recipe_key(reference(RECIPE))
    assert weekly_memory(repo,[person],today=date(2026,12,3))['preference_scores'][key]=={'points':2,'recurring_weekly':True}


def test_real_feedback_change_uses_live_fact_then_refreshes_hash(repo):
    person,=repo.members(); old=pa.refresh_member(repo,person,today=date(2026,12,3),apply=True)
    repo.db._connection.execute('RESET ROLE')
    repo.db.execute("UPDATE kini_private.meals SET feedback='{\"taste\":\"bad\"}',revision=revision+1 WHERE id='ME000002'")
    repo.db._connection.execute('SET ROLE pref_test_app')
    key=recipe_key(reference(RECIPE))
    assert weekly_memory(repo,[person],today=date(2026,12,3))['preference_scores'][key]=={'points':-2,'recurring_weekly':False}
    fresh=pa.refresh_member(repo,person,today=date(2026,12,3),apply=True)
    assert fresh['changed'] and fresh['source_hash']!=old['source_hash']


def test_real_h2_is_hidden_and_disabled_profile_cannot_refresh(repo):
    assert repo.db.execute("SELECT * FROM kini_private.ai_preference_analysis WHERE member_id='M000005'").fetchone() is None
    with pytest.raises(PermissionError):
        pa.refresh_member(repo,{'id':'M000005'},today=date(2026,12,3),apply=True)
    repo.db.set_lg_scope(account_id='H000002'); other=Repo(repo.db,'H000002')
    with pytest.raises(PermissionError):
        pa.refresh_member(other,other.members()[0],today=date(2026,12,3),apply=True)


def test_real_cas_rejects_stale_revision(repo,monkeypatch):
    person,=repo.members(); original=pa.analysis_rows(repo,[person['id']])
    repo.db.execute('UPDATE kini_private.ai_preference_analysis SET revision=revision+1')
    monkeypatch.setattr(pa,'analysis_rows',lambda *args: original)
    with pytest.raises(RuntimeError):
        pa.refresh_member(repo,person,today=date(2026,12,3),apply=True)


def test_real_withdrawal_between_read_and_write_is_rejected(repo,monkeypatch):
    person,=repo.members(); original=pa.analysis_rows(repo,[person['id']])
    repo.db._connection.execute('RESET ROLE')
    repo.db.execute("UPDATE kini_private.members SET consents='[]'")
    repo.db._connection.execute('SET ROLE pref_test_app')
    monkeypatch.setattr(pa,'analysis_rows',lambda *args: original)
    with pytest.raises(RuntimeError):
        pa.refresh_member(repo,person,today=date(2026,12,3),apply=True)


def test_historical_snapshot_is_not_used_as_a_current_week_snapshot(repo):
    person,=repo.members(); pa.refresh_member(repo,person,today=date(2026,11,30),apply=True)
    row=pa.analysis_rows(repo,[person['id']])[person['id']]
    assert row['analysis']['contextual'][0]['expires_at']=='2026-12-07T00:00:00+09:00'
    key=recipe_key(reference(RECIPE))
    assert not weekly_memory(repo,[person],today=date(2026,12,14))['preference_scores'][key]['recurring_weekly']
