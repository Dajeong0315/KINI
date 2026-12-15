"""Retention invalidation boundaries in an owned, network-none PostgreSQL 16.

Opt in with KINI_RUN_VOICE_DB_TESTS=1 and a locally cached postgres:16-alpine.
No external DSN, host port, production snapshot, provider or private path is used.
The real voice CHECK/FKs/current voice guard and observed invalidation bindings
surround the source scenario's simple AI row guard. Production's separate AI
validator and the full combined migration require their own integration suite.
"""
import json
import os
from pathlib import Path
import re
import subprocess
import time
from uuid import uuid4

import pytest

ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.skipif(
    os.getenv("KINI_RUN_VOICE_DB_TESTS") != "1",
    reason="owned network-none PostgreSQL opt-in",
)
PURPOSE = "retention-invalidation-postgres"
CONDITIONS = {
    "meal_type": "dinner", "cook_time_limit_minutes": 30,
    "menu": {"name": None, "cuisine": None}, "purchase_allowed": False,
    "nutrition_focus": [], "ingredient_rules": [],
    "excluded_catalog_recipe_ids": [], "target_recipe_id": None,
}


def literal(value):
    return "'" + str(value).replace("'", "''") + "'"


class OwnedPostgres:
    """Only docker-exec into this exact owned container; never accept a DSN."""
    def __init__(self, cid, name, owner):
        self.cid, self.name, self.owner = cid, name, owner

    def verify(self):
        assert re.fullmatch(r"[0-9a-f]{64}", self.cid)
        inspected = subprocess.run(
            ["docker", "inspect", self.cid], check=True, capture_output=True,
            text=True, encoding="utf-8", timeout=15,
        )
        info = json.loads(inspected.stdout)[0]
        assert info["Id"] == self.cid and info["Name"] == "/" + self.name
        assert info["Config"]["Labels"].get("kini.test.owner") == self.owner
        assert info["Config"]["Labels"].get("kini.test.purpose") == PURPOSE
        assert info["HostConfig"]["NetworkMode"] == "none"
        assert not info["HostConfig"].get("PortBindings")
        assert all(mount["Type"] == "tmpfs" for mount in info.get("Mounts", []))
        return info

    def run(self, sql, *, okay=True):
        # Ownership was checked before initialization and is checked before removal.
        assert re.fullmatch(r"[0-9a-f]{64}", self.cid)
        result = subprocess.run(
            ["docker", "exec", "-i", self.cid, "psql", "-X", "-q", "-A", "-t",
             "-v", "ON_ERROR_STOP=1", "-U", "postgres", "-d", "postgres"],
            input=sql, capture_output=True, text=True, encoding="utf-8", timeout=25,
        )
        if okay:
            assert result.returncode == 0, result.stderr[:1600]
        return result

    def value(self, sql):
        return self.run(sql).stdout.strip().splitlines()[-1]

    def actor(self, actor, scope, sql, *, denied=None):
        principal = {"app": "kini_voice_runtime", "worker": "kini_voice_retention_worker"}[actor]
        role = "SET LOCAL ROLE kini_voice_retention;" if actor == "worker" else ""
        result = self.run(
            f"SET SESSION AUTHORIZATION {principal}; BEGIN;{role}"
            f"SELECT set_config('kini.account_id',{literal(scope)},true);"
            + sql + ";COMMIT;", okay=False,
        )
        if denied is None:
            assert result.returncode == 0, result.stderr[:1600]
        else:
            assert result.returncode != 0, "Forbidden operation succeeded"
            if denied:
                assert denied in result.stderr, result.stderr[:1600]
        return result

    def state(self, member):
        return json.loads(self.value(
            "SELECT to_jsonb(a) FROM kini_private.ai_preference_analysis a "
            "WHERE member_id=" + literal(member)
        ))

    def dialogue(self, account="H000001", member="M000001", *, expired=True):
        sid, tid, first, second = [str(uuid4()) for _ in range(4)]
        age = "interval '721 hours'" if expired else "interval '0 seconds'"
        speaker = "NULL" if member is None else literal(member)
        facts = literal(json.dumps(CONDITIONS)) + "::jsonb"
        # Fixture-only backdating; every original binding is restored before calls.
        sql = f"""
BEGIN;
ALTER TABLE kini_private.conversation_turns DISABLE TRIGGER voice_record_guard;
ALTER TABLE kini_private.conversation_messages DISABLE TRIGGER voice_record_guard;
INSERT INTO kini_private.conversation_sessions
(id,account_id,source_recommendation_id,speaker_member_id,storage_notice_version,
 current_revision,status,started_at,last_activity_at,ended_at)
VALUES ({literal(sid)},{literal(account)},
 (SELECT id FROM kini_private.recommendations WHERE account_id={literal(account)} LIMIT 1),
 {speaker},'voice-text-30d-v1',1,'ended',CURRENT_TIMESTAMP-{age}-interval '1 minute',
 CURRENT_TIMESTAMP-{age}+interval '3 seconds',CURRENT_TIMESTAMP-{age}+interval '3 seconds');
INSERT INTO kini_private.conversation_turns
(id,account_id,session_id,base_revision,revision,action,conditions_before,conditions_after,
 interpretation_status,decision_status,payload_hash,created_at,expires_at)
VALUES ({literal(tid)},{literal(account)},{literal(sid)},0,1,'refine',{facts},{facts},
 'success','proposed',repeat('a',64),CURRENT_TIMESTAMP-{age},
 CURRENT_TIMESTAMP-{age}+interval '720 hours');
"""
        for index, mid, role, mode in ((1, first, "user", "text"), (2, second, "assistant", "system")):
            sql += f"""
INSERT INTO kini_private.conversation_messages
(id,account_id,session_id,turn_id,sequence_no,role,input_mode,content,created_at,expires_at)
VALUES ({literal(mid)},{literal(account)},{literal(sid)},{literal(tid)},{index},
 {literal(role)},{literal(mode)},'synthetic fixture',
 CURRENT_TIMESTAMP-{age}+interval '{index} seconds',CURRENT_TIMESTAMP-{age}+interval '720 hours');
"""
        self.run(sql + """
ALTER TABLE kini_private.conversation_turns ENABLE TRIGGER voice_record_guard;
ALTER TABLE kini_private.conversation_messages ENABLE TRIGGER voice_record_guard;
COMMIT;""")
        return sid, tid


BASE_SCHEMA = """
CREATE SCHEMA kini_private;
CREATE ROLE anon NOLOGIN; CREATE ROLE authenticated NOLOGIN;
CREATE ROLE service_role NOLOGIN; CREATE ROLE kini_app NOLOGIN NOBYPASSRLS;
CREATE ROLE kini_voice_runtime LOGIN INHERIT NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE;
GRANT kini_app TO kini_voice_runtime;
CREATE TABLE kini_private.accounts(id text PRIMARY KEY);
CREATE TABLE kini_private.members(
 id text PRIMARY KEY,account_id text NOT NULL REFERENCES kini_private.accounts ON DELETE CASCADE,
 preferences jsonb NOT NULL DEFAULT '{}',allergies jsonb NOT NULL DEFAULT '[]',
 allergy_status text NOT NULL DEFAULT 'known',label text,UNIQUE(account_id,id));
CREATE TABLE kini_private.recommendations(
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),account_id text NOT NULL REFERENCES kini_private.accounts ON DELETE CASCADE,
 UNIQUE(account_id,id));
"""
AI_SCHEMA = """
SET search_path=kini_private,public;
ALTER TABLE conversation_sessions ADD COLUMN speaker_member_id text;
CREATE TABLE meals(id text PRIMARY KEY,account_id text NOT NULL,member_id text NOT NULL,
 amount numeric NOT NULL DEFAULT 1,
 FOREIGN KEY(account_id,member_id) REFERENCES members(account_id,id) ON DELETE CASCADE);
CREATE TABLE ai_preference_analysis(
 member_id text PRIMARY KEY,account_id text NOT NULL,analysis jsonb NOT NULL DEFAULT '{}',
 status text NOT NULL DEFAULT 'disabled',source_hash text,revision bigint NOT NULL DEFAULT 1,
 learning_enabled boolean NOT NULL DEFAULT false,updated_at timestamptz NOT NULL DEFAULT NOW(),
 FOREIGN KEY(account_id,member_id) REFERENCES members(account_id,id) ON DELETE CASCADE);
CREATE FUNCTION guard_ai_preference_analysis() RETURNS trigger
LANGUAGE plpgsql SET search_path=pg_catalog AS $simple_ai$
BEGIN
 IF TG_OP='UPDATE' THEN
  IF NEW.account_id IS DISTINCT FROM OLD.account_id OR NEW.member_id IS DISTINCT FROM OLD.member_id
   THEN RAISE EXCEPTION 'identity immutable'; END IF;
  IF NEW.revision<>OLD.revision+1 THEN RAISE EXCEPTION 'revision must advance once'; END IF;
 END IF;
 NEW.updated_at:=clock_timestamp(); RETURN NEW;
END $simple_ai$;
CREATE TRIGGER ai_preference_analysis_guard BEFORE INSERT OR UPDATE ON ai_preference_analysis
 FOR EACH ROW EXECUTE FUNCTION guard_ai_preference_analysis();
CREATE FUNCTION invalidate_preference_sources() RETURNS trigger
LANGUAGE plpgsql SET search_path=pg_catalog,kini_private AS $old_invalidation$
BEGIN IF TG_OP='DELETE' THEN RETURN OLD; END IF; RETURN NEW; END $old_invalidation$;
CREATE TRIGGER preference_meal_changed AFTER INSERT OR DELETE OR UPDATE ON meals
 FOR EACH ROW EXECUTE FUNCTION invalidate_preference_sources();
CREATE TRIGGER preference_profile_changed AFTER UPDATE ON members
 FOR EACH ROW EXECUTE FUNCTION invalidate_preference_sources();
CREATE TRIGGER preference_message_changed AFTER INSERT OR DELETE ON conversation_messages
 FOR EACH ROW EXECUTE FUNCTION invalidate_preference_sources();
CREATE TRIGGER preference_session_deleted BEFORE DELETE ON conversation_sessions
 FOR EACH ROW EXECUTE FUNCTION invalidate_preference_sources();
GRANT USAGE ON SCHEMA kini_private TO kini_app;
GRANT SELECT,INSERT,UPDATE,DELETE ON accounts,members,meals,conversation_sessions,
 conversation_turns,conversation_messages TO kini_app;
GRANT SELECT,INSERT,DELETE ON ai_preference_analysis TO kini_app;
GRANT UPDATE(analysis,revision,source_hash,status,learning_enabled) ON ai_preference_analysis TO kini_app;
GRANT SELECT ON ai_preference_analysis TO kini_voice_retention;
GRANT UPDATE(analysis,revision,source_hash,status) ON ai_preference_analysis TO kini_voice_retention;
CREATE POLICY retention_ai_scope ON ai_preference_analysis TO kini_voice_retention
 USING(account_id=nullif(current_setting('kini.account_id',true),''))
 WITH CHECK(account_id=nullif(current_setting('kini.account_id',true),''));
REVOKE EXECUTE ON FUNCTION guard_ai_preference_analysis() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION guard_ai_preference_analysis() TO kini_app;
"""
RESET = """
TRUNCATE kini_private.accounts CASCADE;
INSERT INTO kini_private.accounts VALUES('H000001'),('H000002');
INSERT INTO kini_private.members(id,account_id) VALUES
 ('M000001','H000001'),('M000002','H000001'),('M000005','H000002'),('M000006','H000002');
INSERT INTO kini_private.recommendations(account_id) VALUES('H000001'),('H000002');
INSERT INTO kini_private.ai_preference_analysis(member_id,account_id,status,learning_enabled,source_hash)
VALUES ('M000001','H000001','pending',true,repeat('a',64)),
 ('M000002','H000001','disabled',false,NULL),
 ('M000005','H000002','pending',true,repeat('b',64)),
 ('M000006','H000002','disabled',false,NULL);
"""


def definition_hashes(pg):
    return (
        pg.value("SELECT md5(pg_get_functiondef('kini_private.guard_ai_preference_analysis()'::regprocedure))"),
        pg.value("SELECT md5(string_agg(pg_get_triggerdef(oid),'' ORDER BY tgrelid,tgname)) "
                 "FROM pg_trigger WHERE NOT tgisinternal"),
    )


@pytest.fixture(scope="module")
def owned_pg():
    owner = uuid4().hex
    name = "kini-retention-invalidation-" + owner[:12]
    result = subprocess.run(
        ["docker", "run", "--detach", "--rm", "--pull=never", "--network", "none",
         "--name", name, "--label", "kini.test.owner=" + owner,
         "--label", "kini.test.purpose=" + PURPOSE,
         "--tmpfs", "/var/lib/postgresql/data:rw",
         "-e", "POSTGRES_HOST_AUTH_METHOD=trust", "postgres:16-alpine"],
        capture_output=True, text=True, encoding="utf-8", timeout=30,
    )
    assert result.returncode == 0, "Owned local PostgreSQL image/daemon unavailable"
    cid = result.stdout.strip()
    pg = OwnedPostgres(cid, name, owner)
    try:
        pg.verify()
        for _ in range(60):
            if pg.run("SELECT 1", okay=False).returncode == 0:
                break
            time.sleep(.2)
        else:
            pytest.fail("Owned PostgreSQL did not become ready")
        assert pg.value("SELECT current_setting('server_version_num')::int BETWEEN 160000 AND 169999") == "t"
        pg.run(BASE_SCHEMA)
        voice = (ROOT / "docs/02_기술문서/96_추천_음성대화_DB_설계.sql").read_text(encoding="utf-8")
        # Match current text household IDs, while retaining real voice constraints.
        assert voice.count("account_id uuid NOT NULL") == 3
        voice = voice.replace("account_id uuid NOT NULL", "account_id text NOT NULL")
        old_scope = "nullif(current_setting(''kini.account_id'',true),'''')::uuid"
        assert voice.count(old_scope) == 7
        voice = voice.replace(old_scope, "nullif(current_setting(''kini.account_id'',true),'''')")
        pg.run(voice)
        current = (ROOT / "app/db/compact_v2_contract.sql").read_text(encoding="utf-8")
        functions = list(re.finditer(
            r"CREATE OR REPLACE FUNCTION kini_private\.(compact_json_keys|voice_condition_keys_valid|guard_voice_record)\b.*?\bAS\s+(\$[A-Za-z_]*\$)(.*?)\2\s*;",
            current, re.S | re.I,
        ))
        assert {m.group(1) for m in functions} == {
            "compact_json_keys", "voice_condition_keys_valid", "guard_voice_record",
        }
        for match in functions:
            pg.run(match.group(0))
        pg.run(AI_SCHEMA)
        for table in ("members", "meals", "ai_preference_analysis", "accounts"):
            col = "id" if table == "accounts" else "account_id"
            pg.run(f"ALTER TABLE kini_private.{table} ENABLE ROW LEVEL SECURITY;"
                   f"ALTER TABLE kini_private.{table} FORCE ROW LEVEL SECURITY;"
                   f"CREATE POLICY app_scope ON kini_private.{table} TO kini_app "
                   f"USING({col}=nullif(current_setting('kini.account_id',true),'')) "
                   f"WITH CHECK({col}=nullif(current_setting('kini.account_id',true),''));")
        pg.run((ROOT / "deploy/lg-kini-greenfield/manual/provision_voice_retention_worker.sql").read_text(encoding="utf-8"))
        pg.original_definitions = definition_hashes(pg)
        pg.run((ROOT / "app/db/retention_invalidation.sql").read_text(encoding="utf-8"))
        yield pg
    finally:
        pg.verify()  # Never delete a foreign or network-enabled container.
        subprocess.run(["docker", "rm", "--force", pg.cid], check=True,
                       capture_output=True, text=True, timeout=20)


@pytest.fixture
def case(owned_pg):
    owned_pg.run(RESET)
    yield owned_pg
    assert definition_hashes(owned_pg) == owned_pg.original_definitions


def test_original_ai_guard_and_all_existing_trigger_bindings_are_unchanged(case):
    assert definition_hashes(case) == case.original_definitions


def test_worker_direct_ai_access_and_direct_trigger_calls_are_denied(case):
    assert case.value(
        "SELECT NOT has_table_privilege('kini_voice_retention','kini_private.ai_preference_analysis',"
        "'SELECT,INSERT,UPDATE,DELETE') AND NOT has_any_column_privilege('kini_voice_retention',"
        "'kini_private.ai_preference_analysis','SELECT,INSERT,UPDATE,REFERENCES')"
    ) == "t"
    case.actor("worker", "H000001", "SELECT * FROM kini_private.ai_preference_analysis", denied="")
    case.actor("worker", "H000001", "UPDATE kini_private.ai_preference_analysis SET revision=revision+1", denied="")
    assert case.value(
        "SELECT NOT has_function_privilege('kini_voice_retention',"
        "'kini_private.invalidate_preference_sources()','EXECUTE') "
        "AND NOT has_function_privilege('kini_voice_retention_worker',"
        "'kini_private.invalidate_preference_sources()','EXECUTE') "
        "AND has_function_privilege('kini_app',"
        "'kini_private.invalidate_preference_sources()','EXECUTE')"
    ) == "t"
    for actor in ("worker", "app"):
        case.actor(actor, "H000001", "SELECT kini_private.invalidate_preference_sources()", denied="")


def test_real_worker_expiry_delete_only_derivatively_invalidates_its_household(case):
    sid, tid = case.dialogue()
    before, foreign = case.state("M000001"), case.state("M000005")
    case.actor("worker", "H000001",
               f"DELETE FROM kini_private.conversation_turns WHERE id={literal(tid)} AND expires_at<=CURRENT_TIMESTAMP;"
               f"DELETE FROM kini_private.conversation_sessions WHERE id={literal(sid)}")
    after = case.state("M000001")
    assert after["revision"] == before["revision"] + 3
    assert after["status"] == "pending" and after["analysis"] == {} and after["source_hash"] is None
    assert case.state("M000005") == foreign


def test_null_speaker_does_not_invalidate_any_person(case):
    sid, _ = case.dialogue(member=None)
    before = case.state("M000001")
    case.actor("worker", "H000001", f"DELETE FROM kini_private.conversation_sessions WHERE id={literal(sid)}")
    assert case.state("M000001") == before


def test_disabled_learning_state_is_preserved(case):
    sid, _ = case.dialogue(member="M000002")
    before = case.state("M000002")
    case.actor("worker", "H000001", f"DELETE FROM kini_private.conversation_sessions WHERE id={literal(sid)}")
    assert case.state("M000002") == before


def test_meal_insert_update_delete_invalidate_once_each(case):
    before = case.state("M000001")
    case.actor("app", "H000001",
               "INSERT INTO kini_private.meals(id,account_id,member_id) VALUES('ME-FIXTURE','H000001','M000001');"
               "UPDATE kini_private.meals SET amount=2 WHERE id='ME-FIXTURE';"
               "DELETE FROM kini_private.meals WHERE id='ME-FIXTURE'")
    assert case.state("M000001")["revision"] == before["revision"] + 3


def test_profile_change_invalidates_but_unrelated_label_update_does_not(case):
    before = case.state("M000001")
    case.actor("app", "H000001", "UPDATE kini_private.members SET label='synthetic' WHERE id='M000001'")
    assert case.state("M000001") == before
    case.actor("app", "H000001", """UPDATE kini_private.members SET allergies='["synthetic"]' WHERE id='M000001'""")
    assert case.state("M000001")["revision"] == before["revision"] + 1


def test_real_relation_timing_operation_and_level_are_required(case):
    before = case.state("M000005")
    case.actor("app", "H000002",
               "CREATE TEMP TABLE meals(id text,account_id text,member_id text);"
               "CREATE TRIGGER fake AFTER INSERT ON pg_temp.meals FOR EACH ROW "
               "EXECUTE FUNCTION kini_private.invalidate_preference_sources();"
               "INSERT INTO pg_temp.meals VALUES('fake','H000002','M000005')",
               denied="preference_invalidation_context_forbidden")
    assert case.state("M000005") == before
    bindings = (
        ("meals", "BEFORE INSERT", "ROW",
         "INSERT INTO kini_private.meals VALUES('BAD-TIMING','H000001','M000001',1)"),
        ("members", "AFTER INSERT", "ROW",
         "INSERT INTO kini_private.members(id,account_id) VALUES('BAD-OP','H000001')"),
        ("meals", "AFTER INSERT", "STATEMENT",
         "INSERT INTO kini_private.meals VALUES('BAD-LEVEL','H000001','M000001',1)"),
    )
    for table, operation, level, statement in bindings:
        original = case.state("M000001")
        case.run(f"CREATE TRIGGER fixture_forbidden_context {operation} ON kini_private.{table} "
                 f"FOR EACH {level} EXECUTE FUNCTION kini_private.invalidate_preference_sources()")
        try:
            case.actor("app", "H000001", statement, denied="preference_invalidation_context_forbidden")
            assert case.state("M000001") == original
        finally:
            case.run(f"DROP TRIGGER fixture_forbidden_context ON kini_private.{table}")


def test_actor_scope_uses_session_user_and_requires_matching_guc(case):
    foreign = case.state("M000005")
    # Only this fixture table temporarily drops RLS to exercise the trigger's own guard.
    case.run("ALTER TABLE kini_private.meals DISABLE ROW LEVEL SECURITY")
    try:
        case.actor("app", "H000001",
                   "INSERT INTO kini_private.meals VALUES('CROSS','H000002','M000005',1)",
                   denied="preference_invalidation_scope_mismatch")
        case.actor("app", "",
                   "INSERT INTO kini_private.meals VALUES('NO-SCOPE','H000001','M000001',1)",
                   denied="preference_invalidation_scope_mismatch")
        assert case.state("M000005") == foreign
    finally:
        case.run("ALTER TABLE kini_private.meals ENABLE ROW LEVEL SECURITY")


def test_real_dba_can_import_without_account_guc(case):
    before = case.state("M000005")
    case.run("""SELECT set_config('kini.account_id','',false);
        UPDATE kini_private.members SET allergies='["dba synthetic"]' WHERE id='M000005'""")
    assert case.state("M000005")["revision"] == before["revision"] + 1


def test_partial_expiry_sets_confirmation_fk_null_without_cross_household_effect(case):
    sid, tid = case.dialogue()
    confirmation = str(uuid4())
    case.run(f"""
BEGIN;
ALTER TABLE kini_private.conversation_turns DISABLE TRIGGER voice_record_guard;
INSERT INTO kini_private.conversation_turns
SELECT (jsonb_populate_record(NULL::kini_private.conversation_turns,
 to_jsonb(t)||jsonb_build_object('id',{literal(confirmation)},'base_revision',1,'revision',2,
 'action','confirm','parser_type',NULL,'parser_version',NULL,'interpretation_status','not_applicable',
 'decision_status','confirmed','confirmed_turn_id',{literal(tid)},
 'created_at',CURRENT_TIMESTAMP-interval '720 hours'+interval '5 minutes',
 'expires_at',CURRENT_TIMESTAMP+interval '5 minutes'))).*
FROM kini_private.conversation_turns t WHERE id={literal(tid)};
UPDATE kini_private.conversation_sessions SET current_revision=2,
 last_activity_at=CURRENT_TIMESTAMP-interval '720 hours'+interval '6 minutes',
 ended_at=CURRENT_TIMESTAMP-interval '720 hours'+interval '6 minutes' WHERE id={literal(sid)};
ALTER TABLE kini_private.conversation_turns ENABLE TRIGGER voice_record_guard;
COMMIT;""")
    before, foreign = case.state("M000001"), case.state("M000005")
    case.actor("worker", "H000001",
               f"DELETE FROM kini_private.conversation_turns WHERE id={literal(tid)} AND expires_at<=CURRENT_TIMESTAMP")
    assert case.value(f"SELECT confirmed_turn_id IS NULL AND expires_at>CURRENT_TIMESTAMP "
                      f"FROM kini_private.conversation_turns WHERE id={literal(confirmation)}") == "t"
    assert case.state("M000001")["revision"] == before["revision"] + 2
    assert case.state("M000005") == foreign


def test_learning_withdrawal_stays_disabled_after_source_changes(case):
    case.actor("app", "H000001",
               "UPDATE kini_private.ai_preference_analysis SET learning_enabled=false,status='disabled',"
               "analysis='{}',source_hash=NULL,revision=revision+1 WHERE member_id='M000001'")
    before = case.state("M000001")
    case.actor("app", "H000001",
               """UPDATE kini_private.members SET preferences='{"synthetic":true}' WHERE id='M000001'""")
    assert case.state("M000001") == before


def test_member_delete_cascades_only_its_derived_state(case):
    case.dialogue()
    foreign = case.state("M000005")
    case.actor("app", "H000001", "DELETE FROM kini_private.members WHERE id='M000001'")
    assert case.value("SELECT count(*) FROM kini_private.ai_preference_analysis WHERE member_id='M000001'") == "0"
    assert case.state("M000005") == foreign
    assert case.value("SELECT count(*) FROM kini_private.ai_preference_analysis WHERE account_id='H000002'") == "2"


def test_household_delete_cascades_only_its_derived_state(case):
    case.dialogue(account="H000002", member="M000005", expired=False)
    kept = case.state("M000002")
    case.actor("app", "H000002", "DELETE FROM kini_private.accounts WHERE id='H000002'")
    assert case.value("SELECT count(*) FROM kini_private.ai_preference_analysis WHERE account_id='H000002'") == "0"
    assert case.state("M000002") == kept
