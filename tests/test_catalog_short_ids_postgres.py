"""Reviewed catalog DDL in an owned PG17 container: no network/ports/external DSN."""
import json
import os
from pathlib import Path
import re
import subprocess
import time
from uuid import uuid4

import pytest


pytestmark = pytest.mark.skipif(os.getenv('KINI_RUN_VOICE_DB_TESTS') != '1', reason='owned network-none PG17 opt-in')
ROOT = Path(__file__).resolve().parents[1]
DDL = (ROOT / 'app/db/catalog_short_ids.sql').read_text(encoding='utf-8')
SCHEMA = (ROOT / 'deploy/lg-kini-greenfield/20261203060210_kini_greenfield.sql').read_text(encoding='utf-8')
ACCESS = (ROOT / 'deploy/lg-kini-greenfield/20261203120000_kini_app_access.sql').read_text(encoding='utf-8')
assert len(re.findall(r'^(?:BEGIN|COMMIT);\s*$', ACCESS, re.M)) == 2
SCHEMA += re.sub(r'^(?:BEGIN|COMMIT);\s*$', '', ACCESS, flags=re.M)
RUNTIME_ACCESS = (ROOT / 'deploy/lg-kini-greenfield/20261204005957_kini_app_runtime_permissions.sql').read_text(encoding='utf-8')
assert len(re.findall(r'^(?:BEGIN|COMMIT);\s*$', RUNTIME_ACCESS, re.M)) == 2
SCHEMA += re.sub(r'^(?:BEGIN|COMMIT);\s*$', '', RUNTIME_ACCESS, flags=re.M)
OLD_RELEASE = '10000000-0000-4000-8000-000000000001'
OLD_EVIDENCE = '20000000-0000-4000-8000-000000000001'
OLD_RECIPE = 'recipe:' + OLD_RELEASE + ':legacy-1'


@pytest.fixture(scope='module')
def owned_pg17():
    owner = str(uuid4())
    name = 'kini-catalog-' + owner[:8]
    cid = subprocess.check_output(['docker', 'run', '--detach', '--rm', '--pull=never',
        '--network', 'none', '--name', name, '--label', 'kini.catalog-test.owner=' + owner,
        '--tmpfs', '/var/lib/postgresql/data:rw', '-e', 'POSTGRES_HOST_AUTH_METHOD=trust',
        'postgres:17-alpine'], text=True).strip()
    assert re.fullmatch('[0-9a-f]{64}', cid)
    def guard():
        item, = json.loads(subprocess.check_output(['docker', 'inspect', cid], text=True))
        assert item['Id'] == cid and item['Name'] == '/' + name
        assert item['Config']['Labels']['kini.catalog-test.owner'] == owner
        assert item['HostConfig']['NetworkMode'] == 'none' and not item['HostConfig']['PortBindings']
    def sql(text, *, ok=True):
        guard()
        p = subprocess.run(['docker', 'exec', '-i', cid, 'psql', '-X', '-U', 'postgres',
            '-v', 'ON_ERROR_STOP=1', '-qAt'], input=text, text=True, encoding='utf-8', capture_output=True)
        if ok:
            assert p.returncode == 0, p.stderr
        else:
            assert p.returncode != 0
        return p.stdout, p.stderr
    try:
        for _ in range(60):
            # The image's initdb phase briefly serves a Unix socket, then stops
            # it. TCP becomes ready only on the final server, avoiding that race.
            p = subprocess.run(['docker', 'exec', cid, 'pg_isready', '-h', '127.0.0.1', '-U', 'postgres'], capture_output=True)
            if p.returncode == 0:
                break
            time.sleep(.2)
        else:
            pytest.fail('owned PG17 unavailable')
        sql('CREATE ROLE anon; CREATE ROLE authenticated; CREATE ROLE service_role; CREATE ROLE kini_app;')
        # Tests that need the actual Python adapter use a read-only helper in
        # this same network-none namespace, never a host/external DB URL.
        sql.owned_container = cid
        sql.owned_guard = guard
        yield sql
    finally:
        guard()
        subprocess.run(['docker', 'rm', '--force', cid], check=True, capture_output=True)


def seed():
    return f"""
INSERT INTO sources.registry VALUES ('fixture','fixture','https://synthetic.invalid','approved','fixture');
INSERT INTO sources.releases(id,source_code,source_revision,status,published_at,import_reference)
 VALUES ('{OLD_RELEASE}','fixture','v1','published',now(),'immutable-original');
INSERT INTO sources.active_data_releases(source_code,release_id,cache_version) VALUES ('fixture','{OLD_RELEASE}',7);
INSERT INTO sources.source_records(release_id,external_id,kind,payload_json,payload_sha256) VALUES
 ('{OLD_RELEASE}','legacy-1','recipe','{{"release_id":"{OLD_RELEASE}"}}',repeat('a',64)),
 ('{OLD_RELEASE}','natural-1','recipe','{{}}',repeat('b',64)),
 ('{OLD_RELEASE}','food-1','food','{{}}',repeat('c',64));
INSERT INTO public.ingredients(id,name,category,details) VALUES ('ingredient:bean','fixture','test','{{"release_id":"{OLD_RELEASE}"}}');
INSERT INTO public.recipes(id,name,category,release_id,external_id,nutrition,cooking) VALUES
 ('{OLD_RECIPE}','legacy','test','{OLD_RELEASE}','legacy-1','{{"fiber_g":0.5}}','{{"recipe_ref":{{"id":"{OLD_RECIPE}","release_id":"{OLD_RELEASE}"}},"plan":{{"release_id":"{OLD_RELEASE}"}}}}'),
 ('10000recipe:12345','natural','test','{OLD_RELEASE}','natural-1','{{"fiber_g":null}}','{{}}');
INSERT INTO public.recipe_ingredients(recipe_id,line_no,ingredient_id,quantity_g) VALUES
 ('{OLD_RECIPE}',1,'ingredient:bean',12.5),('10000recipe:12345',1,'ingredient:bean',null);
INSERT INTO public.foods(release_id,external_id,name,basis_amount,basis_unit,energy_kcal) VALUES
 ('{OLD_RELEASE}','food-1','fixture',100,'g',25.5);
INSERT INTO sources.evidence(id,release_id,external_id,field_name,evidence) VALUES
 ('{OLD_EVIDENCE}','{OLD_RELEASE}','legacy-1','nutrition','{{"food":{{"release_id":"{OLD_RELEASE}"}},"original_ingredient":{{"details":{{"release_id":"{OLD_RELEASE}"}}}}}}');
-- Synthetic current F/I/E text boundary. Catalog migration must not touch it.
DO $$ DECLARE c record; BEGIN
 FOR c IN SELECT conname FROM pg_constraint WHERE conrelid='kini_private.inventory_items'::regclass
  AND confrelid='kini_private.fridges'::regclass LOOP
  EXECUTE format('ALTER TABLE kini_private.inventory_items DROP CONSTRAINT %I',c.conname);
 END LOOP;
END $$;
ALTER TABLE kini_private.fridges ALTER COLUMN id DROP DEFAULT,ALTER COLUMN id TYPE text USING id::text;
ALTER TABLE kini_private.inventory_items ALTER COLUMN fridge_id TYPE text USING fridge_id::text,
 ALTER COLUMN id DROP DEFAULT,ALTER COLUMN id TYPE text USING id::text;
ALTER TABLE kini_private.inventory_events ALTER COLUMN id DROP DEFAULT,ALTER COLUMN id TYPE text USING id::text;
ALTER TABLE kini_private.inventory_items ADD FOREIGN KEY(account_id,fridge_id) REFERENCES kini_private.fridges(account_id,id);
INSERT INTO kini_private.accounts(id,login_name,password_hash,household_name)
 VALUES('40000000-0000-4000-8000-000000000001','fixture',repeat('x',30),'fixture');
INSERT INTO kini_private.fridges(id,account_id,name) VALUES('F000001','40000000-0000-4000-8000-000000000001','fixture');
CREATE TEMP TABLE catalog_private_canary AS SELECT to_jsonb(t) body FROM kini_private.fridges t;
ALTER DEFAULT PRIVILEGES IN SCHEMA sources GRANT EXECUTE ON FUNCTIONS TO kini_app;
ALTER DEFAULT PRIVILEGES IN SCHEMA sources GRANT USAGE ON SEQUENCES TO kini_app;
CREATE TEMP TABLE catalog_short_ids_review(approved boolean DEFAULT false,private_refs_reviewed boolean DEFAULT false,backup_sha256 text,source_sha256 text);
INSERT INTO catalog_short_ids_review VALUES(true,true,repeat('d',64),repeat('e',64));
CREATE TEMP TABLE catalog_short_id_map(kind text,old_id text,new_id text);
INSERT INTO catalog_short_id_map VALUES
 ('release','{OLD_RELEASE}','RL000001'),('evidence','{OLD_EVIDENCE}','EV000001'),('recipe','{OLD_RECIPE}','R000001');
CREATE TEMP TABLE catalog_short_expected_tables(schema_name text,table_name text,row_count bigint,row_sha256 text);
DO $$ DECLARE r record; n bigint; d text; BEGIN
 FOR r IN SELECT * FROM (VALUES ('sources','registry'),('sources','releases'),
  ('sources','active_data_releases'),('sources','source_records'),('sources','evidence'),
  ('public','foods'),('public','recipes'),('public','recipe_ingredients'),
  ('public','ingredients'),('public','ingredient_conversions')) v(s,t) LOOP
  EXECUTE format('SELECT count(*),encode(sha256(convert_to(coalesce(string_agg(
   encode(sha256(convert_to(to_jsonb(x)::text,''UTF8'')),''hex''),'''' ORDER BY
   encode(sha256(convert_to(to_jsonb(x)::text,''UTF8'')),''hex'')),''''),''UTF8'')),''hex'') FROM %I.%I x',r.s,r.t) INTO n,d;
  INSERT INTO catalog_short_expected_tables VALUES(r.s,r.t,n,d);
 END LOOP;
END $$;
UPDATE catalog_short_ids_review SET source_sha256=(SELECT encode(sha256(convert_to(jsonb_agg(
 jsonb_build_object('schema',schema_name,'table',table_name,'rows',row_count,'sha256',row_sha256)
 ORDER BY schema_name,table_name)::text,'UTF8')),'hex') FROM catalog_short_expected_tables);
"""


def test_actual_fk_json_source_facts_defaults_and_natural_keys_preserved(owned_pg17):
    check = f"""
DO $$ BEGIN
 IF (SELECT release_id FROM sources.active_data_releases WHERE source_code='fixture')<>'RL000001'
 OR (SELECT cache_version FROM sources.active_data_releases WHERE source_code='fixture')<>7
 OR (SELECT status FROM sources.releases WHERE id='RL000001')<>'published'
 OR (SELECT rights_status FROM sources.registry WHERE code='fixture')<>'approved'
 OR (SELECT payload_json->>'release_id' FROM sources.source_records WHERE external_id='legacy-1')<>'{OLD_RELEASE}'
 OR (SELECT payload_sha256 FROM sources.source_records WHERE external_id='legacy-1')<>repeat('a',64)
 OR (SELECT cooking#>>'{{recipe_ref,id}}' FROM public.recipes WHERE id='R000001')<>'R000001'
 OR (SELECT cooking#>>'{{plan,release_id}}' FROM public.recipes WHERE id='R000001')<>'{OLD_RELEASE}'
 OR (SELECT evidence#>>'{{food,release_id}}' FROM sources.evidence WHERE id='EV000001')<>'RL000001'
 OR (SELECT evidence#>>'{{original_ingredient,details,release_id}}' FROM sources.evidence WHERE id='EV000001')<>'{OLD_RELEASE}'
 OR (SELECT quantity_g FROM public.recipe_ingredients WHERE recipe_id='R000001')<>12.5
 OR EXISTS(SELECT to_jsonb(t) FROM kini_private.fridges t EXCEPT SELECT body FROM catalog_private_canary)
 OR (SELECT atttypid<>'text'::regtype FROM pg_attribute WHERE attrelid='kini_private.fridges'::regclass AND attname='id')
 OR NOT EXISTS(SELECT 1 FROM public.recipes WHERE id='10000recipe:12345')
 OR EXISTS(SELECT 1 FROM pg_constraint WHERE contype='f' AND NOT convalidated)
 OR has_function_privilege('kini_app','sources.next_catalog_id(text)','EXECUTE')
 OR has_sequence_privilege('kini_app','sources.short_rl_id','USAGE')
 THEN RAISE EXCEPTION 'catalog_contract_regression'; END IF;
 IF sources.next_catalog_id('RL')<>'RL000002' OR sources.next_catalog_id('EV')<>'EV000002'
 OR sources.next_catalog_id('R')<>'R000002' THEN RAISE EXCEPTION 'catalog_sequence_regression'; END IF;
END $$;
INSERT INTO sources.releases(source_code,source_revision,status,import_reference)
 VALUES('fixture','v2','staging','new-reviewed-import');
INSERT INTO sources.evidence(release_id,external_id,field_name,evidence)
 VALUES('RL000001','legacy-1','next-proof','{{}}');
DO $$ BEGIN
 IF NOT EXISTS(SELECT 1 FROM sources.releases WHERE id='RL000003')
 OR NOT EXISTS(SELECT 1 FROM sources.evidence WHERE id='EV000003') THEN RAISE EXCEPTION 'catalog_default_regression'; END IF;
END $$;
SET LOCAL ROLE kini_app;
DO $$ BEGIN
 IF (SELECT count(*) FROM sources.active_data_releases WHERE source_code='fixture')<>1
 THEN RAISE EXCEPTION 'published_pointer_missing'; END IF;
END $$;
RESET ROLE;
UPDATE sources.registry SET rights_status='review_required' WHERE code='fixture';
SET LOCAL ROLE kini_app;
DO $$ BEGIN
 IF EXISTS(SELECT 1 FROM sources.active_data_releases WHERE source_code='fixture')
 OR EXISTS(SELECT 1 FROM sources.releases WHERE id='RL000001')
 OR EXISTS(SELECT 1 FROM sources.source_records WHERE release_id='RL000001')
 THEN RAISE EXCEPTION 'unapproved_release_visible'; END IF;
END $$;
RESET ROLE;
SELECT 'catalog_verified'; ROLLBACK;
"""
    out, _ = owned_pg17('BEGIN;' + SCHEMA + seed() + DDL + check)
    assert 'catalog_verified' in out


def test_large_json_rows_receive_one_atomic_update_for_id_release_and_json(owned_pg17):
    audit = """
CREATE TEMP TABLE catalog_row_updates(relation_name text,canonical_id text);
CREATE FUNCTION public.audit_catalog_row_update() RETURNS trigger LANGUAGE plpgsql AS $audit$
BEGIN
 INSERT INTO pg_temp.catalog_row_updates VALUES(TG_TABLE_SCHEMA||'.'||TG_TABLE_NAME,NEW.id::text);
 RETURN NEW;
END $audit$;
CREATE TRIGGER audit_catalog_row_update AFTER UPDATE ON public.ingredients FOR EACH ROW EXECUTE FUNCTION public.audit_catalog_row_update();
CREATE TRIGGER audit_catalog_row_update AFTER UPDATE ON public.recipes FOR EACH ROW EXECUTE FUNCTION public.audit_catalog_row_update();
CREATE TRIGGER audit_catalog_row_update AFTER UPDATE ON sources.evidence FOR EACH ROW EXECUTE FUNCTION public.audit_catalog_row_update();
"""
    proof = """
DO $proof$ BEGIN
 IF (SELECT count(*) FROM catalog_row_updates)<>4
 OR EXISTS(SELECT 1 FROM catalog_row_updates GROUP BY relation_name,canonical_id HAVING count(*)<>1)
 OR NOT EXISTS(SELECT 1 FROM catalog_row_updates WHERE relation_name='public.recipes' AND canonical_id='R000001')
 OR NOT EXISTS(SELECT 1 FROM catalog_row_updates WHERE relation_name='sources.evidence' AND canonical_id='EV000001')
 THEN RAISE EXCEPTION 'each_large_json_row_requires_one_update'; END IF;
END $proof$;
SELECT 'single_atomic_row_update_verified'; ROLLBACK;
"""
    out, _ = owned_pg17('BEGIN;' + SCHEMA + seed() + audit + DDL + proof)
    assert 'single_atomic_row_update_verified' in out


def test_evidence_columns_rewrite_one_heap_without_second_full_json_temp(owned_pg17):
    audit = """
CREATE TEMP TABLE catalog_evidence_alters(id_type oid,release_type oid,heap oid);
CREATE FUNCTION public.audit_catalog_evidence_alter() RETURNS event_trigger
 LANGUAGE plpgsql SET search_path=pg_catalog AS $audit$
BEGIN
 INSERT INTO pg_temp.catalog_evidence_alters
 SELECT a.atttypid,b.atttypid,c.relfilenode FROM pg_class c
 JOIN pg_attribute a ON a.attrelid=c.oid AND a.attname='id'
 JOIN pg_attribute b ON b.attrelid=c.oid AND b.attname='release_id'
 WHERE c.oid='sources.evidence'::regclass;
END $audit$;
CREATE EVENT TRIGGER audit_catalog_evidence_alter ON ddl_command_end
 WHEN TAG IN ('ALTER TABLE') EXECUTE FUNCTION public.audit_catalog_evidence_alter();
INSERT INTO catalog_evidence_alters
 SELECT 'uuid'::regtype,'uuid'::regtype,relfilenode FROM pg_class WHERE oid='sources.evidence'::regclass;
"""
    stage_audit = """
CREATE TEMP TABLE catalog_stage_truncates(heap oid,heap_bytes bigint,toast_heap oid);
CREATE FUNCTION public.audit_catalog_stage_truncate() RETURNS trigger
 LANGUAGE plpgsql SET search_path=pg_catalog AS $stage$
BEGIN
 INSERT INTO pg_temp.catalog_stage_truncates
 SELECT pg_relation_filenode(c.oid),pg_relation_size(c.oid),pg_relation_filenode(c.reltoastrelid)
 FROM pg_class c WHERE c.oid='pg_temp.catalog_short_ids_expected'::regclass;
 RETURN NULL;
END $stage$;
CREATE TRIGGER audit_catalog_stage_truncate AFTER TRUNCATE ON pg_temp.catalog_short_ids_expected
 FOR EACH STATEMENT EXECUTE FUNCTION public.audit_catalog_stage_truncate();
"""
    proof = """
DO $proof$ BEGIN
 IF EXISTS(SELECT 1 FROM catalog_evidence_alters WHERE id_type<>release_type)
 OR (SELECT count(DISTINCT heap) FROM catalog_evidence_alters)<>2
 THEN RAISE EXCEPTION 'evidence_requires_exactly_one_atomic_heap_rewrite'; END IF;
 IF to_regclass('pg_temp.catalog_short_ids_preimage') IS NOT NULL
 OR EXISTS(SELECT 1 FROM catalog_short_ids_expected)
 OR (SELECT count(*) FROM catalog_short_ids_proofs)<>9
 OR (SELECT sum(row_count) FROM catalog_short_ids_proofs)<>(
  SELECT sum(row_count) FROM catalog_short_expected_tables WHERE (schema_name,table_name)<>('sources','registry'))
 THEN RAISE EXCEPTION 'expected_full_proof_without_duplicate_raw_temp_required'; END IF;
 IF (SELECT count(*) FROM catalog_stage_truncates)<>9
 OR (SELECT count(DISTINCT heap) FROM catalog_stage_truncates)<>1
 OR (SELECT count(DISTINCT toast_heap) FROM catalog_stage_truncates)<>1
 OR EXISTS(SELECT 1 FROM catalog_stage_truncates WHERE heap_bytes<>0)
 THEN RAISE EXCEPTION 'single_temp_heap_must_be_reclaimed_in_place_after_each_exact_proof'; END IF;
END $proof$;
DROP EVENT TRIGGER audit_catalog_evidence_alter;
SELECT 'single_evidence_rewrite_and_full_expected_verified'; ROLLBACK;
"""
    split = DDL.index('CREATE TEMP TABLE catalog_short_ids_foreign_keys')
    out, _ = owned_pg17('BEGIN;' + SCHEMA + seed() + audit + DDL[:split] + stage_audit + DDL[split:] + proof)
    assert 'single_evidence_rewrite_and_full_expected_verified' in out


def test_archived_recipe_donor_release_segment_is_exact_without_catalog_resurrection(owned_pg17):
    donor = f'recipe:{OLD_RELEASE}:retired-donor'
    missing = 'recipe:30000000-0000-4000-8000-000000000001:retired-donor'
    check = f"""
DO $$ DECLARE x jsonb; BEGIN
 x:=pg_temp.catalog_rewrite_refs('{{"dish_reference":"{donor}","recipe_ref":{{"id":"{OLD_RECIPE}"}},"candidate_key":"catalog:{donor}","plan":{{"dish_reference":"{donor}"}},"raw":{{"dish_reference":"{donor}"}}}}');
 IF x->>'dish_reference'<>'recipe:RL000001:retired-donor'
 OR x#>>'{{recipe_ref,id}}'<>'R000001'
 OR x->>'candidate_key'<>'catalog:recipe:RL000001:retired-donor'
 OR x#>>'{{plan,dish_reference}}'<>'{donor}'
 OR x#>>'{{raw,dish_reference}}'<>'{donor}'
 OR pg_temp.catalog_rewrite_refs(to_jsonb('{missing}'::text),'dish_reference')#>>'{{}}'<>'{missing}'
 OR pg_temp.catalog_rewrite_refs(to_jsonb('food:{OLD_RELEASE}:123'::text),'dish_reference')#>>'{{}}'<>'food:{OLD_RELEASE}:123'
 OR EXISTS(SELECT 1 FROM public.recipes WHERE id='recipe:RL000001:retired-donor')
 OR (SELECT payload_json->>'release_id' FROM sources.source_records WHERE external_id='legacy-1')<>'{OLD_RELEASE}'
 THEN RAISE EXCEPTION 'archived_recipe_release_segment_regression'; END IF;
END $$;
SELECT 'archived_donor_verified'; ROLLBACK;
"""
    out, _ = owned_pg17('BEGIN;' + SCHEMA + seed() + DDL + check)
    assert 'archived_donor_verified' in out


def _fastpath_matrix_sql():
    """Compare actual fastpath with the full recursive oracle, without table DDL."""
    start = DDL.index('CREATE FUNCTION pg_temp.catalog_rewrite_refs(')
    end = DDL.index('END $rewrite$;', start) + len('END $rewrite$;')
    optimized = DDL[start:end]
    fast_return = " IF v::text !~* '[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}' THEN RETURN v; END IF;"
    assert optimized.count(fast_return) == 1
    reference = optimized.replace(fast_return, '').replace('catalog_rewrite_refs', 'catalog_rewrite_refs_reference')
    donor = f'recipe:{OLD_RELEASE}:retired'
    upper = 'ABCDEFAB-CDEF-4ABC-8ABC-ABCDEFABCDEF'
    values = [None, True, False, 0, 12.5, '', '한글', OLD_RELEASE,
        {'release_id': OLD_RELEASE}, {'출처릴리스': OLD_RELEASE},
        {'recipe_ref': {'id': OLD_RECIPE}}, {'dish_reference': donor},
        {'candidate_key': 'catalog:' + donor}, {'excluded_recipe_ids': [OLD_RECIPE, donor]},
        {'unknown': OLD_RELEASE, 'name': donor},
        {'source_payload': {'release_id': OLD_RELEASE}, 'plan': {'dish_reference': donor}},
        {'dish_reference': 'food:' + OLD_RELEASE + ':123'},
        {'dish_reference': 'recipe:\\u0031' + OLD_RELEASE[1:] + ':123'},
        {'release_id': upper}, {'dish_reference': f'recipe:{upper}:UPPER'}]
    for i in range(32):
        values.extend([{'nutrition': {'energy_kcal': i * 1.5, 'fiber_g': None}, 'items': [i, False]},
            {'nested': [{'release_id': OLD_RELEASE}, {'dish_reference': donor}], 'index': i}])
    rows = ','.join('(' + str(i) + ',' + "'" + json.dumps(v, ensure_ascii=True).replace("'", "''") + "'::jsonb)" for i, v in enumerate(values))
    return f"""BEGIN;
CREATE TEMP TABLE catalog_short_id_map(kind text,old_id text,new_id text);
INSERT INTO catalog_short_id_map VALUES('release','{OLD_RELEASE}','RL000001'),('recipe','{OLD_RECIPE}','R000001'),('release','{upper}','RL000002');
{optimized}
{reference}
CREATE TEMP TABLE fastpath_cases(i integer,v jsonb);
INSERT INTO fastpath_cases VALUES {rows};
DO $$ BEGIN
 IF EXISTS(SELECT 1 FROM fastpath_cases WHERE pg_temp.catalog_rewrite_refs(v) IS DISTINCT FROM pg_temp.catalog_rewrite_refs_reference(v))
 OR pg_temp.catalog_rewrite_refs(NULL::jsonb) IS DISTINCT FROM pg_temp.catalog_rewrite_refs_reference(NULL::jsonb)
 THEN RAISE EXCEPTION 'fastpath_oracle_mismatch'; END IF;
END $$;
SELECT 'fastpath_equivalent:'||count(*) FROM fastpath_cases; ROLLBACK;"""


def test_no_uuid_fastpath_matches_full_recursive_oracle(owned_pg17):
    out, _ = owned_pg17(_fastpath_matrix_sql())
    assert 'fastpath_equivalent:84' in out


def _materialized_json_matrix_sql():
    """Exercise real three-UPDATE and full-row proof fragments, including SQL NULL."""
    def fragment(start, end):
        return DDL[DDL.index(start):DDL.index(end, DDL.index(start))]
    rewrite = fragment('CREATE FUNCTION pg_temp.catalog_rewrite_refs(', '-- Full row proof')
    expected = fragment('CREATE TEMP TABLE catalog_short_ids_expected', 'CREATE TEMP TABLE catalog_short_ids_foreign_keys')
    writes = fragment('DO $catalog_relations$', 'ALTER TABLE sources.releases ADD CONSTRAINT')
    proof = fragment('DO $catalog_facts_proof$', '-- Caller still must validate')
    return f"""BEGIN;
CREATE SCHEMA sources;
CREATE TABLE public.ingredients(id text PRIMARY KEY,details jsonb,untouched numeric);
CREATE TABLE public.recipes(id text PRIMARY KEY,cooking jsonb,untouched numeric);
CREATE TABLE sources.evidence(id uuid PRIMARY KEY,release_id uuid,evidence jsonb,untouched numeric);
-- Empty remaining members of the actual nine-relation expected projection.
CREATE TABLE sources.releases(id uuid);
CREATE TABLE sources.active_data_releases(id text);
CREATE TABLE sources.source_records(id text);
CREATE TABLE public.foods(id text);
CREATE TABLE public.recipe_ingredients(recipe_id text);
CREATE TABLE public.ingredient_conversions(id text);
CREATE TEMP TABLE catalog_short_id_map(kind text,old_id text,new_id text);
INSERT INTO catalog_short_id_map VALUES('release','{OLD_RELEASE}','RL000001'),('recipe','{OLD_RECIPE}','R000001'),('evidence','{OLD_EVIDENCE}','EV000001');
{rewrite}
INSERT INTO public.ingredients VALUES
 ('ingredient:bean','{{"release_id":"{OLD_RELEASE}","fiber_g":null,"raw":{{"release_id":"{OLD_RELEASE}"}}}}',12.5),
 ('ingredient:sql-null',NULL,1),('ingredient:json-null','null',2);
INSERT INTO public.recipes VALUES('{OLD_RECIPE}','{{"recipe_ref":{{"id":"{OLD_RECIPE}"}},"quantity_g":5,"plan":{{"release_id":"{OLD_RELEASE}"}}}}',20);
INSERT INTO sources.evidence VALUES('{OLD_EVIDENCE}',NULL,'{{"food":{{"release_id":"{OLD_RELEASE}"}},"fiber_g":0.5}}',30);
-- The former write expressions form the column oracle before PK conversion.
CREATE TEMP TABLE json_column_oracle AS
 SELECT 'ingredients'::text t,id,pg_temp.catalog_rewrite_refs(details) v FROM public.ingredients
 UNION ALL SELECT 'recipes',id,pg_temp.catalog_rewrite_refs(cooking) FROM public.recipes
 UNION ALL SELECT 'evidence',id::text,pg_temp.catalog_rewrite_refs(evidence) FROM sources.evidence;
{expected}
CREATE TEMP TABLE catalog_short_expected_tables(schema_name text,table_name text,row_count bigint,row_sha256 text);
INSERT INTO catalog_short_expected_tables SELECT s,t,n FROM (VALUES
 ('sources','registry',0),('sources','releases',0),('sources','active_data_releases',0),
 ('sources','source_records',0),('sources','evidence',1),('public','foods',0),
 ('public','recipes',1),('public','recipe_ingredients',0),('public','ingredients',3),
 ('public','ingredient_conversions',0)) v(s,t,n);
DO $initial_hashes$ DECLARE r record; h text; BEGIN
 FOR r IN SELECT * FROM catalog_short_expected_tables WHERE (schema_name,table_name)<>('sources','registry') LOOP
  EXECUTE format($raw$
   SELECT encode(sha256(convert_to(coalesce(string_agg(
    encode(sha256(convert_to(to_jsonb(t)::text,'UTF8')),'hex'),'' ORDER BY
    encode(sha256(convert_to(to_jsonb(t)::text,'UTF8')),'hex')),''),'UTF8')),'hex') FROM %I.%I t
  $raw$,r.schema_name,r.table_name) INTO h;
  UPDATE catalog_short_expected_tables e SET row_sha256=h WHERE e.schema_name=r.schema_name AND e.table_name=r.table_name;
 END LOOP;
END $initial_hashes$;
{writes}
{proof}
DO $$ BEGIN
 IF EXISTS(SELECT 1 FROM catalog_short_ids_expected)
 OR (SELECT sum(row_count) FROM catalog_short_ids_proofs)<>5
 OR (SELECT count(*) FROM catalog_short_ids_proofs WHERE full_row_proven)<>9
 OR NOT (SELECT details IS NULL FROM public.ingredients WHERE id='ingredient:sql-null')
 OR NOT (SELECT details IS NOT NULL AND details='null'::jsonb FROM public.ingredients WHERE id='ingredient:json-null')
 OR EXISTS(SELECT 1 FROM json_column_oracle o JOIN public.ingredients i ON o.t='ingredients' AND o.id=i.id WHERE o.v IS DISTINCT FROM i.details)
 OR (SELECT v FROM json_column_oracle WHERE t='recipes') IS DISTINCT FROM (SELECT cooking FROM public.recipes)
 OR (SELECT v FROM json_column_oracle WHERE t='evidence') IS DISTINCT FROM (SELECT evidence FROM sources.evidence)
 THEN RAISE EXCEPTION 'materialized_json_or_null_mismatch'; END IF;
END $$;
SELECT 'materialized_json_equivalent:5'; ROLLBACK;"""


def test_materialized_expected_json_updates_match_original_and_preserve_null_storage(owned_pg17):
    out, _ = owned_pg17(_materialized_json_matrix_sql())
    assert 'materialized_json_equivalent:5' in out


@pytest.mark.parametrize('tamper_future_chunk', [False, True])
def test_frozen_keys_cover_multiple_chunks_and_reject_same_table_future_changes(owned_pg17, tamper_future_chunk):
    extra = """
INSERT INTO public.ingredients(id,name,category,details)
 SELECT 'ingredient:chunk'||lpad(i::text,3,'0'),'fixture chunk '||i,'test','{}' FROM generate_series(1,200) i;
INSERT INTO public.ingredients(id,name,category,details) VALUES('ingredient:zzzz','fixture last','test','{}');
"""
    fixture = seed().replace('CREATE TEMP TABLE catalog_short_expected_tables', extra + 'CREATE TEMP TABLE catalog_short_expected_tables', 1)
    trigger = """
CREATE FUNCTION public.tamper_future_chunk() RETURNS trigger LANGUAGE plpgsql AS $tamper$
BEGIN
 IF NEW.id='ingredient:bean' THEN UPDATE public.ingredients SET name='unexpected' WHERE id='ingredient:zzzz'; END IF;
 RETURN NEW;
END $tamper$;
CREATE TRIGGER tamper_future_chunk BEFORE UPDATE ON public.ingredients FOR EACH ROW EXECUTE FUNCTION public.tamper_future_chunk();
""" if tamper_future_chunk else ''
    proof = """
DO $proof$ BEGIN
 IF (SELECT row_count FROM catalog_short_ids_proofs WHERE schema_name='public' AND table_name='ingredients')<>202
 OR (SELECT count(*) FROM catalog_short_ids_proofs WHERE full_row_proven)<>9
 OR EXISTS(SELECT 1 FROM catalog_short_chunk_keys)
 OR EXISTS(SELECT 1 FROM catalog_short_chunk_hashes)
 OR EXISTS(SELECT 1 FROM catalog_short_ids_expected)
 THEN RAISE EXCEPTION 'incomplete_chunked_relation_proof'; END IF;
END $proof$;
SELECT 'frozen_chunks_verified'; ROLLBACK;
"""
    out, error = owned_pg17('BEGIN;' + SCHEMA + fixture + trigger + DDL + proof, ok=not tamper_future_chunk)
    if tamper_future_chunk:
        assert 'catalog_short_ids_chunk_source_changed' in error
        out, _ = owned_pg17("SELECT to_regclass('public.ingredients') IS NULL;")
        assert out.strip() == 't'
    else:
        assert 'frozen_chunks_verified' in out


@pytest.mark.parametrize('change,error', [
    ('UPDATE catalog_short_ids_review SET approved=false;', 'catalog_short_ids_backup_or_private_contract_pending'),
    ('UPDATE catalog_short_ids_review SET approved=null;', 'catalog_short_ids_backup_or_private_contract_pending'),
    ('UPDATE public.ingredients SET nutrition=\'{"fiber_g":1}\';', 'catalog_short_ids_stale_preimage'),
    ("UPDATE catalog_short_ids_review SET source_sha256=repeat('a',64);", 'catalog_short_ids_source_manifest_mismatch'),
    ("DELETE FROM catalog_short_id_map WHERE kind='release';", 'catalog_short_ids_incomplete_primary_map'),
    ("INSERT INTO catalog_short_id_map VALUES('release','30000000-0000-4000-8000-000000000001','RL000001');", 'catalog_short_ids_non_bijective_or_invalid_map'),
    ("UPDATE catalog_short_id_map SET new_id='EV000002' WHERE kind='release';", 'catalog_short_ids_non_bijective_or_invalid_map'),
    ("CREATE TABLE public.unreviewed_release_child(release_id uuid);", 'catalog_short_ids_unreviewed_release_column'),
    ("ALTER TABLE kini_private.fridges ADD COLUMN catalog_release_id uuid REFERENCES sources.releases(id);", 'catalog_short_ids_unreviewed_external_foreign_key'),
    ("CREATE FUNCTION public.fixture_bad_update() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN NEW.nutrition='{}'; RETURN NEW; END $$; CREATE TRIGGER fixture_bad_update BEFORE UPDATE ON public.recipes FOR EACH ROW EXECUTE FUNCTION public.fixture_bad_update();", 'catalog_short_ids_non_identity_fact_changed'),
    ("CREATE FUNCTION public.fixture_changes_future() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN UPDATE public.ingredients SET name='unexpected'; RETURN NULL; END $$; CREATE TRIGGER fixture_changes_future AFTER UPDATE ON sources.releases FOR EACH STATEMENT EXECUTE FUNCTION public.fixture_changes_future();", 'catalog_short_ids_unprocessed_source_changed'),
    ("CREATE FUNCTION public.fixture_changes_proven() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN UPDATE public.recipes SET nutrition='{}'; RETURN NULL; END $$; CREATE TRIGGER fixture_changes_proven AFTER UPDATE ON public.ingredients FOR EACH STATEMENT EXECUTE FUNCTION public.fixture_changes_proven();", 'catalog_short_ids_post_proof_fact_changed'),
    ("CREATE POLICY fixture_uuid_cast ON sources.releases FOR SELECT TO kini_app USING(id::text::uuid IS NOT NULL);", 'catalog_short_ids_policy_uuid_cast_requires_review'),
])
def test_unreviewed_or_incomplete_input_rolls_back_without_partial_schema(owned_pg17, change, error):
    _, stderr = owned_pg17('BEGIN;' + SCHEMA + seed() + change + DDL + 'COMMIT;', ok=False)
    assert error in stderr
    out, _ = owned_pg17("SELECT to_regclass('sources.releases') IS NULL;")
    assert out.strip() == 't'


def test_fragment_cannot_run_without_review_tables(owned_pg17):
    _, error = owned_pg17('BEGIN;' + SCHEMA + DDL, ok=False)
    assert 'catalog_short_ids_review_pending' in error


def test_existing_bypass_recipe_writer_keeps_only_its_namespace_not_acl_only_actors(owned_pg17):
    from scripts.catalog.build_pasta_recipe_sql import build
    generated_type = re.search(r'\br ([^;]+); lines jsonb;', build()).group(1)
    before = """
ALTER ROLE service_role BYPASSRLS;
GRANT INSERT ON public.recipes TO service_role,anon,authenticated;
"""
    check = """
DO $$ BEGIN
 IF NOT has_function_privilege('service_role','sources.next_catalog_id(text)','EXECUTE')
 OR has_function_privilege('anon','sources.next_catalog_id(text)','EXECUTE')
 OR has_function_privilege('authenticated','sources.next_catalog_id(text)','EXECUTE')
 OR has_function_privilege('kini_app','sources.next_catalog_id(text)','EXECUTE')
 OR has_sequence_privilege('service_role','sources.short_rl_id','USAGE') THEN
  RAISE EXCEPTION 'allocator_capability_regression'; END IF;
END $$;
SET LOCAL ROLE service_role;
DO $$ BEGIN
 IF sources.next_catalog_id('R')<>'R000002' THEN RAISE EXCEPTION 'existing_recipe_writer_broken'; END IF;
 INSERT INTO public.recipes(name,category) VALUES('default-generated','fixture');
 IF NOT EXISTS(SELECT 1 FROM public.recipes WHERE id='R000003' AND name='default-generated')
 OR NOT EXISTS(SELECT 1 FROM public.recipes WHERE id='10000recipe:12345') THEN
  RAISE EXCEPTION 'recipe_default_or_natural_key_regression'; END IF;
 BEGIN
  INSERT INTO public.recipes(id,name,category) VALUES('50000000-0000-4000-8000-000000000001','invalid','fixture');
  RAISE EXCEPTION 'explicit_uuid_reintroduced';
 EXCEPTION WHEN check_violation THEN NULL; END;
 BEGIN PERFORM sources.next_catalog_id('RL'); RAISE EXCEPTION 'release_namespace_escalated';
 EXCEPTION WHEN insufficient_privilege THEN NULL; END;
 BEGIN PERFORM sources.next_catalog_id('EV'); RAISE EXCEPTION 'evidence_namespace_escalated';
 EXCEPTION WHEN insufficient_privilege THEN NULL; END;
END $$;
RESET ROLE;
DO $$ BEGIN
 IF (SELECT last_value FROM sources.short_rl_id)<>1 OR (SELECT last_value FROM sources.short_ev_id)<>1 THEN
  RAISE EXCEPTION 'denied_namespace_counter_changed'; END IF;
END $$;
ROLLBACK;
"""
    typed_probe = f"""DO $$ DECLARE r {generated_type}; BEGIN
 SELECT release_id INTO STRICT r FROM sources.active_data_releases WHERE source_code='fixture';
 IF r::text<>'RL000001' THEN RAISE EXCEPTION 'source_writer_release_type_regression'; END IF;
END $$;"""
    owned_pg17('BEGIN;' + SCHEMA + seed() + before + DDL + typed_probe + check)


def test_actual_postgres_writer_defaults_returning_and_outer_rollback(owned_pg17):
    owned_pg17('BEGIN;' + SCHEMA + seed() + DDL + 'COMMIT;')
    program = r'''
import sys
sys.path.insert(0,'/work')
import psycopg
from app.services.postgres_repository import PostgresConnection,hybrid_row
from app.services.catalog_writes import create_release,add_evidence
with psycopg.connect('host=127.0.0.1 port=5432 dbname=postgres user=postgres',row_factory=hybrid_row) as raw:
 db=PostgresConnection(raw)
 with raw.transaction(force_rollback=True):
  release=create_release(db,source_code='fixture',source_revision='new-import',import_reference='immutable')
  assert release=='RL000002'
  raw.execute("INSERT INTO sources.source_records(release_id,external_id,kind,payload_json,payload_sha256) VALUES(%s,'new-food','food','{}',repeat('a',64))",(release,))
  evidence=add_evidence(db,release_id=release,external_id='new-food',field_name='new-proof',evidence={'quantity':12.5,'original':'unchanged'})
  assert evidence=='EV000002'
 assert raw.execute("SELECT count(*) FROM sources.releases WHERE source_revision='new-import'").fetchone()[0]==0
 assert raw.execute("SELECT count(*) FROM sources.evidence WHERE field_name='new-proof'").fetchone()[0]==0
 print('writer_defaults_and_outer_rollback_verified')
'''
    try:
        owned_pg17.owned_guard()
        result = subprocess.run(['docker', 'run', '--rm', '--pull=never', '--read-only',
            '--network', 'container:' + owned_pg17.owned_container, '--tmpfs', '/tmp:rw',
            '-e', 'PYTHONDONTWRITEBYTECODE=1', '--mount', 'type=bind,source=' + str(ROOT) + ',target=/work,readonly',
            'kini-b-runtime-verify:20261127', 'python', '-c', program], text=True, encoding='utf-8', capture_output=True)
        assert result.returncode == 0, result.stderr
        assert 'writer_defaults_and_outer_rollback_verified' in result.stdout
    finally:
        owned_pg17('DROP SCHEMA kini_private,sources,public CASCADE; CREATE SCHEMA public;')
