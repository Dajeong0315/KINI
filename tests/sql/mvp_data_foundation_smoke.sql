-- Synthetic-only PostgreSQL smoke check. Run in a transaction and roll back.
DO $smoke$
DECLARE
    h1 bigint; h2 bigint; m1 bigint; m2 bigint; sess bigint;
    record_key bigint; item_key bigint; req uuid; client_key uuid;
    trace uuid; ai_id uuid; job1 uuid; job2 uuid; result_count integer;
    v_status text; v_write boolean; row_ids bigint[];
BEGIN
    INSERT INTO households(name) VALUES ('Synthetic migration fixture') RETURNING id INTO h1;
    INSERT INTO households(name) VALUES ('Synthetic other household') RETURNING id INTO h2;
    INSERT INTO members(household_id,name,age) VALUES (h1,'Synthetic member',30) RETURNING id INTO m1;
    INSERT INTO members(household_id,name,age) VALUES (h2,'Synthetic other member',31) RETURNING id INTO m2;
    INSERT INTO meal_sessions(household_id,meal_type) VALUES (h1,'home') RETURNING id INTO sess;
    INSERT INTO meal_records(session_id,eaten_at) VALUES (sess,'2026-12-01T12:00:00+09:00')
        RETURNING id INTO record_key;
    INSERT INTO meal_record_items(record_id,member_id,servings) VALUES (record_key,m1,1)
        RETURNING id INTO item_key;
    INSERT INTO meal_intake_state(record_item_id,meal_date,meal_slot) VALUES (item_key,'2026-12-01','lunch');

    client_key := gen_random_uuid();
    SELECT request_id, should_write INTO req, v_write FROM begin_meal_save(h1,client_key,repeat('a',64));
    IF NOT v_write THEN RAISE EXCEPTION 'first request did not start'; END IF;
    SELECT should_write INTO v_write FROM begin_meal_save(h1,client_key,repeat('a',64));
    IF v_write THEN RAISE EXCEPTION 'duplicate request started'; END IF;
    BEGIN
        PERFORM begin_meal_save(h1,client_key,repeat('b',64));
        RAISE EXCEPTION 'digest mismatch was not rejected';
    EXCEPTION WHEN invalid_parameter_value THEN NULL;
    END;
    BEGIN
        PERFORM finish_meal_save(h2,req,ARRAY[item_key]);
        RAISE EXCEPTION 'cross-household request accepted';
    EXCEPTION WHEN no_data_found THEN NULL;
    END;
    IF finish_meal_save(h1,req,ARRAY[]::bigint[]) <> 'not_saved' THEN
        RAISE EXCEPTION 'not_saved result missing';
    END IF;
    SELECT should_write INTO v_write FROM begin_meal_save(h1,client_key,repeat('a',64));
    IF v_write THEN RAISE EXCEPTION 'save retried automatically'; END IF;
    SELECT should_write INTO v_write FROM begin_meal_save(h1,client_key,repeat('a',64),true);
    IF NOT v_write THEN RAISE EXCEPTION 'explicit retry failed'; END IF;
    IF finish_meal_save(h1,req,ARRAY[item_key,item_key]) <> 'saved' THEN
        RAISE EXCEPTION 'saved result missing';
    END IF;
    SELECT request_status, record_item_ids INTO v_status,row_ids FROM get_meal_save_result(h1,client_key);
    IF v_status <> 'saved' OR row_ids <> ARRAY[item_key] THEN RAISE EXCEPTION 'saved result did not replay'; END IF;
    SELECT count(*) INTO result_count FROM get_meal_save_result(h2,client_key);
    IF result_count <> 0 THEN RAISE EXCEPTION 'another household read the saved result'; END IF;

    INSERT INTO nutrition_intake_status(record_item_id,nutrient_code,meal_revision,status,pending_reason)
        VALUES(item_key,'sugar_g',1,'pending','basis_missing');
    INSERT INTO nutrition_recalc_jobs(record_item_id,nutrient_code,meal_revision)
        VALUES(item_key,'sugar_g',1) RETURNING id INTO job1;
    UPDATE meal_intake_state SET revision=2 WHERE record_item_id=item_key;
    UPDATE nutrition_intake_status SET meal_revision=2 WHERE record_item_id=item_key;
    IF apply_nutrition_recalculation(job1,3,'fixture','fixture/v1') THEN
        RAISE EXCEPTION 'stale nutrition job wrote an amount';
    END IF;
    INSERT INTO nutrition_recalc_jobs(record_item_id,nutrient_code,meal_revision)
        VALUES(item_key,'sugar_g',2) RETURNING id INTO job2;
    IF NOT apply_nutrition_recalculation(job2,0,'fixture','fixture/v2') THEN
        RAISE EXCEPTION 'confirmed zero failed';
    END IF;
    IF apply_nutrition_recalculation(job2,3,'fixture','fixture/v2') THEN
        RAISE EXCEPTION 'duplicate job overwrote amount';
    END IF;
    IF NOT EXISTS(SELECT 1 FROM nutrition_intakes WHERE record_item_id=item_key AND nutrient='sugar_g' AND amount=0)
        THEN RAISE EXCEPTION 'confirmed zero not recorded'; END IF;
    DELETE FROM nutrition_intakes WHERE record_item_id=item_key;
    DELETE FROM meal_record_items WHERE id=item_key;
    IF apply_nutrition_recalculation(job2,1,'fixture','fixture/v2')
        THEN RAISE EXCEPTION 'deleted item was recreated'; END IF;
    SELECT record_item_ids INTO row_ids FROM get_meal_save_result(h1,client_key);
    IF cardinality(row_ids) <> 0 THEN RAISE EXCEPTION 'deleted data still returned'; END IF;

    trace := gen_random_uuid(); ai_id := gen_random_uuid();
    BEGIN
        INSERT INTO event_log(id,household_id,subject_member_id,attempt_id,event_name,surface,occurred_at)
        VALUES(trace,h1,m2,gen_random_uuid(),'meal_started','web',now());
        RAISE EXCEPTION 'cross-household log accepted';
    EXCEPTION WHEN foreign_key_violation THEN NULL;
    END;
    INSERT INTO event_log(id,household_id,subject_member_id,attempt_id,event_name,surface,occurred_at)
        VALUES(trace,h1,m1,gen_random_uuid(),'meal_started','web',now());
    INSERT INTO ai_call_log(id,trigger_event_id,call_type,provider_code,model_version,started_at)
        VALUES(ai_id,trace,'llm','fixture','model/v1',now());
    BEGIN
        INSERT INTO ai_call_log(id,trigger_event_id,call_type,provider_code,model_version,started_at)
        VALUES(gen_random_uuid(),trace,'llm','fixture','model/v1',now());
        RAISE EXCEPTION 'duplicate AI call accepted';
    EXCEPTION WHEN unique_violation THEN NULL;
    END;
    DELETE FROM members WHERE id=m1;
    IF EXISTS(SELECT 1 FROM ai_call_log WHERE id=ai_id)
        THEN RAISE EXCEPTION 'linked AI call not erased'; END IF;
END
$smoke$;
