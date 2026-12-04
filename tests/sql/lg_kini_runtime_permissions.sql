-- Synthetic rehearsal only. Run with psql -v ON_ERROR_STOP=1 in a disposable DB.
-- The database name guard prevents accidental execution on the hosted project.
DO $$ BEGIN
    ASSERT current_database() = 'kini_permissions_test', 'disposable test DB required';
END $$;
BEGIN;
INSERT INTO kini_private.accounts(id,login_name,password_hash,household_name) VALUES
 ('10000000-0000-0000-0000-000000000001','permission-a',repeat('x',20),'Synthetic A'),
 ('10000000-0000-0000-0000-000000000002','permission-b',repeat('x',20),'Synthetic B');
INSERT INTO kini_private.members(id,account_id,name,age) VALUES
 ('20000000-0000-0000-0000-000000000001','10000000-0000-0000-0000-000000000001','A',30),
 ('20000000-0000-0000-0000-000000000002','10000000-0000-0000-0000-000000000002','B',30);
INSERT INTO sources.registry(code,name,documentation_url,rights_status) VALUES
 ('test-public','public','https://example.com','approved'),
 ('test-private','private','https://example.com','internal');
INSERT INTO sources.releases(id,source_code,source_revision,status,published_at,import_reference) VALUES
 ('30000000-0000-0000-0000-000000000001','test-public','active','published',now(),'synthetic'),
 ('30000000-0000-0000-0000-000000000002','test-private','active','published',now(),'synthetic'),
 ('30000000-0000-0000-0000-000000000003','test-public','pending','validated',NULL,'synthetic'),
 ('30000000-0000-0000-0000-000000000004','test-public','old','published',now(),'synthetic');
INSERT INTO sources.active_data_releases(source_code,release_id) VALUES
 ('test-public','30000000-0000-0000-0000-000000000001'),
 ('test-private','30000000-0000-0000-0000-000000000002');
INSERT INTO sources.source_records(release_id,external_id,kind,payload_json)
 SELECT id,'sample','recipe','{}' FROM sources.releases;
INSERT INTO sources.evidence(release_id,external_id,field_name,evidence)
 SELECT id,'sample','test','{}' FROM sources.releases;

SET LOCAL ROLE kini_app;
SELECT set_config('kini.account_id','','true'),set_config('kini.login_name','','true');
DO $$ BEGIN
 ASSERT (SELECT count(*) FROM kini_private.accounts)=0, 'missing scope leaked accounts';
 ASSERT (SELECT count(*) FROM kini_private.members)=0, 'missing scope leaked members';
 ASSERT (SELECT count(*) FROM sources.registry)=1;
 ASSERT (SELECT count(*) FROM sources.active_data_releases)=1;
 ASSERT (SELECT count(*) FROM sources.releases)=1;
 ASSERT (SELECT count(*) FROM sources.source_records)=1;
 ASSERT (SELECT count(*) FROM sources.evidence)=1;
END $$;
SELECT set_config('kini.login_name','permission-a',true);
DO $$ DECLARE n integer; BEGIN
 ASSERT (SELECT count(*) FROM kini_private.accounts)=1, 'login lookup broken';
 UPDATE kini_private.accounts SET auth_version=auth_version+1;
 GET DIAGNOSTICS n=ROW_COUNT; ASSERT n=0, 'login scope allowed account update';
END $$;
SELECT set_config('kini.login_name','',true),
       set_config('kini.account_id','10000000-0000-0000-0000-000000000001',true);
DO $$ DECLARE n integer; BEGIN
 ASSERT (SELECT count(*) FROM kini_private.accounts)=1;
 UPDATE kini_private.accounts SET settings='{"test":true}',auth_version=auth_version+1,updated_at=now();
 GET DIAGNOSTICS n=ROW_COUNT; ASSERT n=1;
 ASSERT (SELECT auth_version FROM kini_private.accounts)=2;
 -- Column grants must reject privilege and ownership changes.
 BEGIN
  UPDATE kini_private.accounts SET password_hash=repeat('y',20);
  RAISE EXCEPTION 'password update unexpectedly allowed';
 EXCEPTION WHEN insufficient_privilege THEN NULL; END;
 BEGIN
  PERFORM consents FROM kini_private.accounts;
  RAISE EXCEPTION 'unneeded account SELECT unexpectedly allowed';
 EXCEPTION WHEN insufficient_privilege THEN NULL; END;
 BEGIN
  UPDATE kini_private.members SET account_id='10000000-0000-0000-0000-000000000002';
  RAISE EXCEPTION 'household reassignment unexpectedly allowed';
 EXCEPTION WHEN insufficient_privilege OR check_violation THEN NULL; END;
END $$;

-- Real trigger execution exercises helper-function privileges as well as RLS.
INSERT INTO kini_private.recommendations(id,account_id,request_key,participant_ids,conditions,candidates,status,completed_at)
 VALUES ('40000000-0000-0000-0000-000000000001','10000000-0000-0000-0000-000000000001',gen_random_uuid(),
 '["20000000-0000-0000-0000-000000000001"]','{}',
 '[{"id":"50000000-0000-0000-0000-000000000001","rank":1,"recipe_ref":{"source":"test","id":"sample","version":"1"}}]',
 'completed',now());
UPDATE kini_private.recommendations SET selected_candidate_id='50000000-0000-0000-0000-000000000001';
INSERT INTO kini_private.cooking_sessions(id,account_id,recommendation_id,recipe_ref,menu_name,planned_servings,ingredients)
 VALUES ('60000000-0000-0000-0000-000000000001','10000000-0000-0000-0000-000000000001',
 '40000000-0000-0000-0000-000000000001','{"source":"test","id":"sample","version":"1"}','Synthetic menu',1,'[]');
UPDATE kini_private.cooking_sessions SET ingredients='[]',revision=revision+1,updated_at=now(),status='completed',completed_at=now();
INSERT INTO kini_private.meals(id,account_id,member_id,meal_date,meal_slot,status,items,save_request_key,payload_hash,confirmed_at)
 VALUES ('70000000-0000-0000-0000-000000000001','10000000-0000-0000-0000-000000000001',
 '20000000-0000-0000-0000-000000000001',CURRENT_DATE,'lunch','skipped','[]',gen_random_uuid(),repeat('a',64),now());
UPDATE kini_private.meals SET feedback='{}',revision=revision+1,updated_at=now();
INSERT INTO kini_private.inventory_items(id,account_id,name,quantity,unit)
 VALUES ('80000000-0000-0000-0000-000000000001','10000000-0000-0000-0000-000000000001','Synthetic stock',10,'g');
UPDATE kini_private.inventory_items SET quantity=10,weight_info='{"status":"unknown","grams":null}',updated_at=now();
INSERT INTO kini_private.inventory_events(id,account_id,request_key,payload_hash,event_type,source,items)
 VALUES ('90000000-0000-0000-0000-000000000001','10000000-0000-0000-0000-000000000001',gen_random_uuid(),repeat('a',64),'stock_out','manual',
 '[{"id":"a0000000-0000-0000-0000-000000000001","inventory_item_id":"80000000-0000-0000-0000-000000000001","delta":-1,"unit":"g"}]');
UPDATE kini_private.inventory_events SET items='[{"id":"a0000000-0000-0000-0000-000000000001","inventory_item_id":"80000000-0000-0000-0000-000000000001","delta":-1,"unit":"g","before":10,"after":9}]',status='applied',applied_at=now();
DO $$ BEGIN
 ASSERT (SELECT quantity FROM kini_private.inventory_items)=9, 'stock trigger did not apply';
END $$;

-- Another household cannot read/update any of A's business rows or insert into A.
SELECT set_config('kini.account_id','10000000-0000-0000-0000-000000000002',true);
DO $$ DECLARE t text; n integer; BEGIN
 FOREACH t IN ARRAY ARRAY['recommendations','cooking_sessions','meals','inventory_events','inventory_items'] LOOP
  EXECUTE format('SELECT count(*) FROM kini_private.%I',t) INTO n;
  ASSERT n=0, 'cross-household read: '||t;
 END LOOP;
 UPDATE kini_private.recommendations SET selected_candidate_id=NULL;
 GET DIAGNOSTICS n=ROW_COUNT; ASSERT n=0;
 UPDATE kini_private.cooking_sessions SET revision=revision+1;
 GET DIAGNOSTICS n=ROW_COUNT; ASSERT n=0;
 UPDATE kini_private.meals SET revision=revision+1;
 GET DIAGNOSTICS n=ROW_COUNT; ASSERT n=0;
 UPDATE kini_private.inventory_events SET status='rejected';
 GET DIAGNOSTICS n=ROW_COUNT; ASSERT n=0;
 UPDATE kini_private.inventory_items SET quantity=0;
 GET DIAGNOSTICS n=ROW_COUNT; ASSERT n=0;
 BEGIN
  INSERT INTO kini_private.cooking_sessions(account_id,recipe_ref,menu_name)
  VALUES ('10000000-0000-0000-0000-000000000001','{"source":"test","id":"sample","version":"1"}','Denied');
  RAISE EXCEPTION 'cross-household insert unexpectedly allowed';
 EXCEPTION WHEN insufficient_privilege THEN NULL; END;
 BEGIN
  DELETE FROM kini_private.meals;
  RAISE EXCEPTION 'DELETE unexpectedly allowed';
 EXCEPTION WHEN insufficient_privilege THEN NULL; END;
END $$;
ROLLBACK;
-- A new transaction must have no residual household/login scope.
BEGIN;
SET LOCAL ROLE kini_app;
DO $$ BEGIN
 ASSERT nullif(current_setting('kini.account_id',true),'') IS NULL;
 ASSERT nullif(current_setting('kini.login_name',true),'') IS NULL;
 ASSERT (SELECT count(*) FROM kini_private.accounts)=0;
END $$;
ROLLBACK;
