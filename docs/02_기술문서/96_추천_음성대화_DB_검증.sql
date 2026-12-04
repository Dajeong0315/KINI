-- KPI-VOICE-01: synthetic checks, disposable DB ONLY.
-- Prerequisites: greenfield (-1), app access, then 96 design SQL.
-- psql -v ON_ERROR_STOP=1 -f 96_추천_음성대화_DB_검증.sql
BEGIN;
CREATE TEMP TABLE voice_test_marker (id integer);
CREATE FUNCTION pg_temp.expect_error(statement text, expected_state text) RETURNS void
LANGUAGE plpgsql SECURITY INVOKER AS $$
BEGIN
    BEGIN
        EXECUTE statement;
    EXCEPTION WHEN OTHERS THEN
        IF SQLSTATE = expected_state THEN RETURN; END IF;
        RAISE EXCEPTION 'expected %, got %: %', expected_state, SQLSTATE, SQLERRM;
    END;
    RAISE EXCEPTION 'expected error %, statement succeeded', expected_state;
END;
$$;
CREATE FUNCTION pg_temp.assert_true(value boolean, label text) RETURNS void
LANGUAGE plpgsql SECURITY INVOKER AS $$
BEGIN
    IF value IS DISTINCT FROM true THEN RAISE EXCEPTION 'failed: %',label; END IF;
END;
$$;

INSERT INTO kini_private.accounts(id,login_name,password_hash,household_name) VALUES
 ('00000000-0000-0000-0000-000000000001','voice-test-a',repeat('x',30),'synthetic A'),
 ('00000000-0000-0000-0000-000000000002','voice-test-b',repeat('x',30),'synthetic B');
INSERT INTO kini_private.members(id,account_id,name,age) VALUES
 ('00000000-0000-0000-0000-000000000011','00000000-0000-0000-0000-000000000001','A',30),
 ('00000000-0000-0000-0000-000000000012','00000000-0000-0000-0000-000000000002','B',30);
INSERT INTO kini_private.recommendations(id,account_id,request_key,participant_ids,status,completed_at) VALUES
 ('00000000-0000-0000-0000-000000000021','00000000-0000-0000-0000-000000000001',gen_random_uuid(),
  '["00000000-0000-0000-0000-000000000011"]','failed',now()),
 ('00000000-0000-0000-0000-000000000022','00000000-0000-0000-0000-000000000002',gen_random_uuid(),
  '["00000000-0000-0000-0000-000000000012"]','failed',now());

SET LOCAL ROLE kini_app;
SELECT set_config('kini.account_id','00000000-0000-0000-0000-000000000001',true);
INSERT INTO kini_private.conversation_sessions(id,account_id,source_recommendation_id,storage_notice_version)
 VALUES ('00000000-0000-0000-0000-000000000031','00000000-0000-0000-0000-000000000001',
 '00000000-0000-0000-0000-000000000021','notice-v1');
SELECT pg_temp.expect_error($q$INSERT INTO kini_private.conversation_sessions(account_id,source_recommendation_id,storage_notice_version)
 VALUES ('00000000-0000-0000-0000-000000000001','00000000-0000-0000-0000-000000000022','v1')$q$,'23503');
SELECT pg_temp.expect_error($q$INSERT INTO kini_private.conversation_sessions(account_id,storage_notice_version)
 VALUES ('00000000-0000-0000-0000-000000000002','v1')$q$,'42501');

-- First proposal and a cumulative second proposal. No recommendation execution.
INSERT INTO kini_private.conversation_turns
 (id,account_id,session_id,base_revision,revision,action,parser_type,parser_version,
 extracted_changes,changed_fields,conditions_before,conditions_after,interpretation_status,decision_status,payload_hash)
 VALUES ('00000000-0000-0000-0000-000000000041','00000000-0000-0000-0000-000000000001',
 '00000000-0000-0000-0000-000000000031',0,1,'refine','rule','18fb303',
 '{"cook_time_limit_minutes":20}','["cook_time_limit_minutes"]','{}','{"cook_time_limit_minutes":20}',
 'success','proposed',repeat('a',64));
INSERT INTO kini_private.conversation_turns
 (id,account_id,session_id,base_revision,revision,action,parser_type,parser_version,
 extracted_changes,changed_fields,conditions_before,conditions_after,interpretation_status,decision_status,payload_hash)
 VALUES ('00000000-0000-0000-0000-000000000042','00000000-0000-0000-0000-000000000001',
 '00000000-0000-0000-0000-000000000031',1,2,'refine','rule','18fb303',
 '{"required_ingredients":["브로콜리"]}','["required_ingredients"]','{"cook_time_limit_minutes":20}',
 '{"cook_time_limit_minutes":20,"required_ingredients":["브로콜리"]}','success','proposed',repeat('b',64));
UPDATE kini_private.conversation_sessions SET current_revision=2,last_activity_at=clock_timestamp()
 WHERE id='00000000-0000-0000-0000-000000000031' AND current_revision=0;
SELECT pg_temp.assert_true((SELECT count(*)=2 AND bool_and(execution_status='not_requested')
 FROM kini_private.conversation_turns),'draft storage never executes recommendation');

-- The featured-ingredient extension changes JSON allowlists, not table layout.
SAVEPOINT featured_contract;
INSERT INTO kini_private.conversation_turns
 (id,account_id,session_id,base_revision,revision,action,parser_type,parser_version,
 extracted_changes,changed_fields,conditions_before,conditions_after,interpretation_status,decision_status,payload_hash)
 VALUES ('00000000-0000-0000-0000-000000000048','00000000-0000-0000-0000-000000000001',
 '00000000-0000-0000-0000-000000000031',2,3,'refine','rule','featured-v1',
 '{"featured_ingredients":["브로콜리"]}','["featured_ingredients"]',
 '{"cook_time_limit_minutes":20,"required_ingredients":["브로콜리"]}',
 '{"cook_time_limit_minutes":20,"required_ingredients":["브로콜리"],"featured_ingredients":["브로콜리"]}',
 'success','proposed',repeat('f',64));
SELECT pg_temp.assert_true((SELECT conditions_after->'featured_ingredients'='["브로콜리"]'::jsonb
 FROM kini_private.conversation_turns WHERE id='00000000-0000-0000-0000-000000000048'),
 'featured ingredient patch and snapshot retain the validated field');
ROLLBACK TO SAVEPOINT featured_contract;
SELECT pg_temp.expect_error($q$INSERT INTO kini_private.conversation_turns
 (id,account_id,session_id,base_revision,revision,action,conditions_before,conditions_after,
 interpretation_status,decision_status,payload_hash)
 VALUES ('00000000-0000-0000-0000-000000000042','00000000-0000-0000-0000-000000000001',
 '00000000-0000-0000-0000-000000000031',2,3,'refine','{}','{}','success','proposed',repeat('b',64))$q$,'23505');
SELECT pg_temp.expect_error($q$INSERT INTO kini_private.conversation_turns
 (id,account_id,session_id,base_revision,revision,action,conditions_before,conditions_after,
 interpretation_status,decision_status,payload_hash)
 VALUES (gen_random_uuid(),'00000000-0000-0000-0000-000000000001',
 '00000000-0000-0000-0000-000000000031',1,2,'refine','{}','{}','success','proposed',repeat('b',64))$q$,'23505');

INSERT INTO kini_private.conversation_messages(account_id,session_id,turn_id,sequence_no,role,input_mode,content)
 VALUES ('00000000-0000-0000-0000-000000000001','00000000-0000-0000-0000-000000000031',
 '00000000-0000-0000-0000-000000000042',1,'user','voice','브로콜리 먹고 싶어'),
 ('00000000-0000-0000-0000-000000000001','00000000-0000-0000-0000-000000000031',
 '00000000-0000-0000-0000-000000000042',2,'assistant','system','20분 이내, 브로콜리를 포함할까요?');
SELECT pg_temp.assert_true((SELECT bool_and(m.expires_at=t.expires_at)
 FROM kini_private.conversation_messages m JOIN kini_private.conversation_turns t ON t.id=m.turn_id),
 'messages inherit turn expiry');
SELECT pg_temp.assert_true((SELECT bool_and(expires_at=created_at+interval '720 hours')
 FROM kini_private.conversation_turns),'exact 30-day lifetime');
SELECT pg_temp.expect_error($q$INSERT INTO kini_private.conversation_messages(account_id,session_id,turn_id,sequence_no,role,input_mode,content)
 VALUES ('00000000-0000-0000-0000-000000000001','00000000-0000-0000-0000-000000000031',
 '00000000-0000-0000-0000-000000000042',3,'user','voice','retry')$q$,'23505');
SELECT pg_temp.expect_error($q$UPDATE kini_private.conversation_messages SET content='edited'$q$,'42501');
SELECT pg_temp.expect_error($q$UPDATE kini_private.conversation_turns SET conditions_after='{}'$q$,'42501');
SELECT pg_temp.expect_error($q$INSERT INTO kini_private.conversation_turns
 (id,account_id,session_id,base_revision,revision,action,conditions_before,conditions_after,
 interpretation_status,decision_status,payload_hash,extracted_changes)
 VALUES (gen_random_uuid(),'00000000-0000-0000-0000-000000000001','00000000-0000-0000-0000-000000000031',
 2,3,'refine','{}','{}','success','proposed',repeat('c',64),'{"raw_prompt":"forbidden"}')$q$,'23514');
SELECT pg_temp.expect_error($q$INSERT INTO kini_private.conversation_turns
 (id,account_id,session_id,base_revision,revision,action,conditions_before,conditions_after,
 interpretation_status,decision_status,payload_hash,confirmed_turn_id)
 VALUES (gen_random_uuid(),'00000000-0000-0000-0000-000000000001','00000000-0000-0000-0000-000000000031',
 2,3,'confirm','{}','{}','not_applicable','confirmed',repeat('c',64),
 '00000000-0000-0000-0000-000000000041')$q$,'23514');

INSERT INTO kini_private.conversation_turns
 (id,account_id,session_id,base_revision,revision,action,conditions_before,conditions_after,
 interpretation_status,decision_status,payload_hash,confirmed_turn_id)
 VALUES ('00000000-0000-0000-0000-000000000043','00000000-0000-0000-0000-000000000001',
 '00000000-0000-0000-0000-000000000031',2,3,'confirm',
 '{"cook_time_limit_minutes":20,"required_ingredients":["브로콜리"]}',
 '{"cook_time_limit_minutes":20,"required_ingredients":["브로콜리"]}',
 'not_applicable','confirmed',repeat('c',64),'00000000-0000-0000-0000-000000000042');
UPDATE kini_private.conversation_turns SET execution_status='unknown'
 WHERE id='00000000-0000-0000-0000-000000000043';
SELECT pg_temp.expect_error($q$UPDATE kini_private.conversation_turns
 SET result_recommendation_id='00000000-0000-0000-0000-000000000022'
 WHERE id='00000000-0000-0000-0000-000000000043'$q$,'23503');

SELECT set_config('kini.account_id','00000000-0000-0000-0000-000000000002',true);
SELECT pg_temp.assert_true((SELECT count(*)=0 FROM kini_private.conversation_messages),'other account cannot read');
DELETE FROM kini_private.conversation_sessions;
SELECT set_config('kini.account_id','',true);
SELECT pg_temp.assert_true((SELECT count(*)=0 FROM kini_private.conversation_turns),'missing scope cannot read');
SELECT set_config('kini.account_id','00000000-0000-0000-0000-000000000001',true);
SELECT pg_temp.assert_true((SELECT count(*)=1 FROM kini_private.conversation_sessions),'other account cannot delete');

-- Admin-only synthetic clock shift: never execute against a live database.
RESET ROLE;
ALTER TABLE kini_private.conversation_turns DISABLE TRIGGER voice_record_guard;
UPDATE kini_private.conversation_turns SET created_at=created_at-interval '31 days',expires_at=expires_at-interval '31 days'
 WHERE id='00000000-0000-0000-0000-000000000042';
ALTER TABLE kini_private.conversation_turns ENABLE TRIGGER voice_record_guard;
ALTER TABLE kini_private.conversation_messages DISABLE TRIGGER voice_record_guard;
UPDATE kini_private.conversation_messages SET created_at=created_at-interval '31 days',expires_at=expires_at-interval '31 days';
ALTER TABLE kini_private.conversation_messages ENABLE TRIGGER voice_record_guard;
SET LOCAL ROLE kini_app;
SELECT pg_temp.assert_true((SELECT count(*)=0 FROM kini_private.conversation_messages),'expired text hidden before physical purge');
SET LOCAL ROLE kini_voice_retention;
SELECT set_config('kini.account_id','00000000-0000-0000-0000-000000000002',true);
SELECT pg_temp.assert_true((SELECT count(*)=0 FROM kini_private.conversation_turns),'retention role also isolates accounts');
SELECT set_config('kini.account_id','00000000-0000-0000-0000-000000000001',true);
DELETE FROM kini_private.conversation_turns WHERE expires_at<=statement_timestamp();
SELECT pg_temp.assert_true((SELECT count(*)=0 FROM kini_private.conversation_messages),'expiry cascades to messages');
SELECT pg_temp.assert_true((SELECT confirmed_turn_id IS NULL FROM kini_private.conversation_turns
 WHERE id='00000000-0000-0000-0000-000000000043'),'expired proposal detaches confirmation safely');
SELECT pg_temp.expect_error($q$INSERT INTO kini_private.conversation_sessions(account_id,storage_notice_version)
 VALUES ('00000000-0000-0000-0000-000000000001','v1')$q$,'42501');

SET LOCAL ROLE kini_app;
DELETE FROM kini_private.conversation_sessions;
SELECT pg_temp.assert_true((SELECT count(*)=0 FROM kini_private.conversation_turns),'session deletion cascades');
RESET ROLE;
SELECT pg_temp.assert_true((SELECT count(*)=2 FROM kini_private.recommendations),'conversation deletion preserves recommendations');
SELECT pg_temp.assert_true((SELECT count(*)=3 FROM pg_class WHERE oid IN
 ('kini_private.conversation_sessions'::regclass,'kini_private.conversation_turns'::regclass,
 'kini_private.conversation_messages'::regclass) AND relrowsecurity AND relforcerowsecurity),'three forced RLS tables');
SELECT pg_temp.assert_true(NOT has_table_privilege('anon','kini_private.conversation_messages','SELECT')
 AND NOT has_table_privilege('authenticated','kini_private.conversation_messages','SELECT')
 AND NOT has_table_privilege('service_role','kini_private.conversation_messages','SELECT'),'public roles have no new access');
SELECT pg_temp.assert_true(NOT pg_has_role('kini_app','kini_voice_retention','MEMBER')
 AND NOT (SELECT rolbypassrls OR rolcanlogin FROM pg_roles WHERE rolname='kini_voice_retention'),
 'app cannot assume retention role and cleanup has no login or RLS bypass');
ROLLBACK;
SELECT 'KPI-VOICE-01: all design checks passed (fixtures rolled back)' AS result;
