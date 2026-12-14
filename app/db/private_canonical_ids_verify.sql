-- Fail the caller transaction if a non-identity fact changed. Dynamic counts,
-- all existing private rows; never overwrite rows from an earlier snapshot.
DO $preserve$ DECLARE b record; expected jsonb; actual jsonb; mapped text; s record; changed boolean; seq_value bigint; seq_called boolean; voice_hash text; voice_count bigint;
BEGIN
 FOR b IN SELECT * FROM private_identity_before LOOP
 expected:=b.body;
 IF b.table_name IN ('cooking_sessions','conversation_messages','operation_logs') THEN
 SELECT new_id INTO STRICT mapped FROM private_identity_map WHERE kind=CASE b.table_name WHEN 'cooking_sessions' THEN 'CS' WHEN 'conversation_messages' THEN 'CM' ELSE 'OL' END AND account_id=b.body->>'account_id' AND old_id=b.body->>'id';
 expected:=jsonb_set(expected,'{id}',to_jsonb(mapped));
 END IF;
 IF b.table_name='cooking_sessions' THEN
 SELECT * INTO STRICT s FROM pg_temp.private_cooking_stage WHERE before_row->>'id'=b.body->>'id';
 changed:=(b.body->'ingredients',b.body->'review') IS DISTINCT FROM (s.ingredients,s.review);
 expected:=expected||jsonb_build_object('request_key',kini_private.private_nonce_storage((b.body->>'id')::uuid),'ingredients',s.ingredients,'review',s.review,'revision',(b.body->>'revision')::integer+CASE WHEN changed THEN 1 ELSE 0 END);
 ELSIF b.table_name='inventory_events' AND b.body->>'cooking_session_id' IS NOT NULL THEN
 SELECT new_id INTO STRICT mapped FROM private_identity_map WHERE kind='CS' AND account_id=b.body->>'account_id' AND old_id=b.body->>'cooking_session_id';
 expected:=jsonb_set(expected,'{cooking_session_id}',to_jsonb(mapped));
 ELSIF b.table_name='recommendations' THEN
 expected:=jsonb_set(expected,'{candidates}',(SELECT coalesce(jsonb_agg(jsonb_set(x,'{id}',to_jsonb(m.new_id)) ORDER BY ord),'[]'::jsonb) FROM jsonb_array_elements(b.body->'candidates') WITH ORDINALITY a(x,ord) JOIN private_identity_map m ON m.kind='CA' AND m.account_id=b.body->>'account_id' AND m.old_id=x->>'id'));
 IF b.body->>'selected_candidate_id' IS NOT NULL THEN SELECT new_id INTO STRICT mapped FROM private_identity_map WHERE kind='CA' AND account_id=b.body->>'account_id' AND old_id=b.body->>'selected_candidate_id'; expected:=jsonb_set(expected,'{selected_candidate_id}',to_jsonb(mapped)); END IF;
 ELSIF b.table_name='meals' THEN expected:=jsonb_set(expected,'{items}',pg_temp.private_references(expected->'items',expected->>'account_id'));
 ELSIF b.table_name='operation_logs' THEN expected:=jsonb_set(expected,'{details}',pg_temp.private_references(expected->'details',expected->>'account_id'));
 ELSIF b.table_name='ai_preference_analysis' THEN expected:=jsonb_set(expected,'{analysis}',pg_temp.private_references(expected->'analysis',expected->>'account_id'));
 END IF;
 IF b.table_name='ai_preference_analysis' THEN
 SELECT to_jsonb(x) INTO STRICT actual FROM kini_private.ai_preference_analysis x WHERE account_id=expected->>'account_id' AND member_id=expected->>'member_id';
 ELSIF b.table_name='external_meal_members' THEN
 SELECT to_jsonb(x) INTO STRICT actual FROM kini_private.external_meal_members x WHERE account_id=expected->>'account_id' AND meal_id=expected->>'meal_id' AND member_id=expected->>'member_id';
 ELSE EXECUTE format('SELECT to_jsonb(x) FROM kini_private.%I x WHERE id::text=$1',b.table_name) INTO STRICT actual USING expected->>'id'; END IF;
 IF b.table_name='cooking_sessions' AND changed THEN
 IF (actual-'updated_at') IS DISTINCT FROM (expected-'updated_at') OR (actual->>'updated_at')::timestamptz < (b.body->>'updated_at')::timestamptz THEN RAISE EXCEPTION 'cooking_non_identity_facts_changed'; END IF;
 ELSIF actual IS DISTINCT FROM expected THEN RAISE EXCEPTION 'non_identity_facts_changed_%',b.table_name; END IF;
 END LOOP;
 FOR b IN SELECT table_name,count(*) n FROM private_identity_before GROUP BY table_name LOOP
 EXECUTE format('SELECT to_jsonb(count(*)) FROM kini_private.%I',b.table_name) INTO actual;
 IF actual<>to_jsonb(b.n) THEN RAISE EXCEPTION 'private_row_count_changed_%',b.table_name; END IF;
 END LOOP;
 FOR b IN SELECT * FROM private_voice_before LOOP
 mapped:=b.old_id;
 IF b.table_name='conversation_messages' THEN SELECT new_id INTO STRICT mapped FROM private_identity_map WHERE kind='CM' AND account_id=b.account_id AND old_id=b.old_id; END IF;
 EXECUTE format('SELECT encode(sha256(convert_to((to_jsonb(x)%s)::text,''UTF8'')),''hex'') FROM kini_private.%I x WHERE account_id=$1 AND id::text=$2',CASE WHEN b.table_name='conversation_messages' THEN ' - ''id''' ELSE '' END,b.table_name) INTO STRICT voice_hash USING b.account_id,mapped;
 IF voice_hash IS DISTINCT FROM b.content_sha256 THEN RAISE EXCEPTION 'original_voice_hash_changed'; END IF;
 END LOOP;
 FOR b IN SELECT table_name,count(*) n FROM private_voice_before GROUP BY table_name LOOP
 EXECUTE format('SELECT count(*) FROM kini_private.%I',b.table_name) INTO voice_count;
 IF voice_count<>b.n THEN RAISE EXCEPTION 'original_voice_row_count_changed'; END IF;
 END LOOP;
 IF EXISTS(SELECT 1 FROM pg_constraint WHERE connamespace='kini_private'::regnamespace AND contype IN ('f','c') AND NOT convalidated) THEN RAISE EXCEPTION 'unvalidated_private_constraint'; END IF;
 -- PostgreSQL does not re-evaluate stored CHECK rows when a validator function
 -- changes. Check actual payloads, including unmapped/deleted message evidence.
 IF EXISTS(SELECT 1 FROM kini_private.ai_preference_analysis WHERE NOT kini_private.member_ai_preference_valid(analysis)) THEN RAISE EXCEPTION 'unresolved_message_evidence_or_invalid_analysis'; END IF;
 IF EXISTS(SELECT 1 FROM kini_private.recommendations r CROSS JOIN LATERAL jsonb_array_elements(r.candidates) x WHERE r.conditions ? 'menu' AND NOT kini_private.compact_candidate_valid(x,r.warnings)) THEN RAISE EXCEPTION 'invalid_canonical_candidate'; END IF;
 IF EXISTS(SELECT 1 FROM kini_private.cooking_sessions c WHERE NOT kini_private.compact_cooking_review_valid(c.review,ARRAY(SELECT x->>'id' FROM jsonb_array_elements(c.ingredients) x),c.account_id)) THEN RAISE EXCEPTION 'invalid_canonical_cooking_review'; END IF;
 IF EXISTS(SELECT 1 FROM private_identity_triggers saved JOIN pg_trigger t ON t.tgrelid=saved.table_name AND t.tgname=saved.tgname WHERE t.tgenabled<>saved.tgenabled) THEN RAISE EXCEPTION 'trigger_not_restored'; END IF;
 IF EXISTS(SELECT 1 FROM private_identity_rls saved JOIN pg_class c USING(oid) WHERE (c.relrowsecurity,c.relforcerowsecurity) IS DISTINCT FROM (saved.relrowsecurity,saved.relforcerowsecurity)) THEN RAISE EXCEPTION 'private_rls_flags_changed'; END IF;
 FOR b IN SELECT * FROM private_identity_sequences LOOP
 EXECUTE format('SELECT last_value,is_called FROM %s',b.sequence_name) INTO seq_value,seq_called;
 IF (seq_value,seq_called) IS DISTINCT FROM (b.last_value,b.is_called) THEN RAISE EXCEPTION 'original_sequence_changed'; END IF;
 END LOOP;
END $preserve$;
