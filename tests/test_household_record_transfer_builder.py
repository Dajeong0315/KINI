from copy import deepcopy
import pytest
from scripts.database.build_household_record_transfer import build, review_sql, required_allocations, TABLES, SOURCE, TARGET, MEMBERS

NS = "1da56886-c7b9-42ac-870c-fef5df2c843a"


def fixture():
    tables = {a:{t:[] for t in TABLES} for a in (SOURCE,TARGET)}
    for old,new in MEMBERS.items():
        tables[SOURCE]["members"].append({"id":old,"account_id":SOURCE})
        tables[TARGET]["members"].append({"id":new,"account_id":TARGET})
    tables[SOURCE]["recommendations"] = [{"id":"RC000002","account_id":SOURCE,"request_key":"N"+"A"*22,"participant_ids":["M000005"],"candidates":[{"id":"CA000002","review":{"can_start":True}}],"selected_candidate_id":"CA000002"}]
    tables[SOURCE]["cooking_sessions"] = [{"id":"CS000002","account_id":SOURCE,"request_key":"N"+"A"*22,"recommendation_id":"RC000002","status":"active","ingredients":[{"id":"L001","grams":400}],"review":{"line_keys":{"L001":"old-key"}}}]
    def item(name,quantity,kcal):
        return {"name":name,"quantity":quantity,"cooking_session_id":"CS000002","nutrition":{"energy_kcal":{"status":"calculated","amount":kcal},"sugar_g":{"status":"UNKNOWN","amount":None}},"ingredients":[{"allocated_quantity":400,"consumed_quantity":400}]}
    for identifier,member,date,slot,name,q,kcal in [("ME001316","M000005","2026-12-07","dinner","돈까스",2,1120),("ME001305","M000007","2026-12-10","lunch","[시연] 새우 리조또",1,987)]:
        tables[SOURCE]["meals"].append({"id":identifier,"account_id":SOURCE,"member_id":member,"meal_date":date,"meal_slot":slot,"items":[item(name,q,kcal)],"status":"confirmed","feedback":{},"revision":1,"meal_session_id":"MS000002","confirmed_at":"2026-12-10T12:00:00+09:00","save_request_key":"old","payload_hash":"a"*64})
    old=deepcopy(tables[SOURCE]["meals"][0]);old.update(id="ME000001",account_id=TARGET,member_id="M000001",meal_session_id="MS000001");old["items"]=[item("기존",1,272)];old["items"][0]["cooking_session_id"]=None
    tables[TARGET]["meals"]=[old]
    snapshot={"identity_contract":"canonical_short_n23_v1","tables":tables}
    prefixes={"recommendations":"RC","candidates":"CA","cooking_sessions":"CS","external_meals":"EM","meals":"ME","meal_sessions":"MS"}
    alloc={kind:{old:prefixes[kind]+str(900000+i).zfill(6) for i,old in enumerate(ids)} for kind,ids in required_allocations(snapshot).items()}
    return snapshot,alloc


def test_approved_copy_preserves_original_and_unknown():
    snapshot,alloc=fixture();before=deepcopy(snapshot)
    p=build(snapshot,alloc,NS)
    assert snapshot==before and p["execution_gate"] is False
    assert p["meal_updates"][0]["id"]=="ME000001"
    copied=p["meal_updates"][0]["items"][1]
    assert copied["quantity"]==1 and copied["nutrition"]["energy_kcal"]["amount"]==560
    assert copied["ingredients"][0]["consumed_quantity"]==200
    assert copied["nutrition"]["sugar_g"]=={"status":"UNKNOWN","amount":None}
    assert p["inserts"]["meals"][0]["items"][0]["nutrition"]["energy_kcal"]["amount"]==493.5
    assert p["inserts"]["meals"][0]["items"][0]["name"]=="새우 리조또"


def test_role_mapping_and_new_nonces_are_deterministic():
    s,a=fixture();p=build(s,a,NS)
    assert p==build(s,a,NS)
    r=p["inserts"]["recommendations"][0]
    assert r["participant_ids"]==["M000001"] and r["selected_candidate_id"]==a["candidates"]["CA000002"]
    c=p["inserts"]["cooking_sessions"][0]
    assert c["request_key"].startswith("N") and len(c["request_key"])==23
    assert c["review"]["line_keys"]["L001"]!="old-key"
    assert p["inserts"]["meals"][0]["meal_session_id"]=="MS000001"
    assert p["meal_updates"][0]["meal_session_id"]=="MS000001"


def test_source_and_allocations_fail_closed():
    s,a=fixture();a["cooking_sessions"]["CS000002"]="CS000002"
    with pytest.raises(ValueError,match="collision"):build(s,a,NS)
    s,a=fixture();s["tables"][SOURCE]["meals"][0]["items"][0]["quantity"]=3
    with pytest.raises(ValueError,match="scale value drift"):build(s,a,NS)


def test_active_source_confirmation_cannot_be_replayed():
    s,a=fixture();s["tables"][SOURCE]["cooking_sessions"][0]["review"]["confirmation"]={}
    with pytest.raises(ValueError,match="active source has confirmation"):build(s,a,NS)


def test_sql_gates_before_locks_and_dml_and_exact_source_cas():
    s,a=fixture();p=build(s,a,NS);sql=review_sql(s,p)
    assert "VALUES(false)" in sql
    assert sql.index("household_transfer_native_review_required")<sql.index("LOCK TABLE")<sql.index("INSERT INTO kini_private.recommendations")
    assert sql.count("household_transfer_source_drift_")==12 and "EXCEPT ALL" in sql
    assert "UPDATE kini_private.meals" in sql and sql.rstrip().endswith("COMMIT;")
    p["execution_gate"]=True
    with pytest.raises(ValueError,match="never enables"):review_sql(s,p)


def test_completed_copy_has_no_h2_inventory_or_approval_reuse():
    s,a=fixture();c=s["tables"][SOURCE]["cooking_sessions"][0]
    c["status"]="completed";c["review"]["plan"]={"confirmation_hash":"old-approval"}
    c["review"]["confirmation"]={"participant_ids":["M000005"],"portions":[{"member_id":"M000005","ingredients":[{"inventory_exact":True}]}],"usage":[{"inventory_exact":True}],"inventory_event_ids":["E000077"],"inventory_pending":[{}],"request_key":"N"+"A"*22,"meal_request_key":"old-meal","payload_hash":"a"*64,"meal_record_ids":["ME001316"]}
    p=build(s,a,NS);r=p["inserts"]["cooking_sessions"][0]["review"]
    assert "confirmation_hash" not in r["plan"]
    assert r["confirmation"]["inventory_event_ids"]==[] and r["confirmation"]["meal_record_ids"]==["ME000001"]
    assert r["confirmation"]["portions"][0]["member_id"]=="M000001"
    assert r["confirmation"]["payload_hash"]!="a"*64
    assert "inventory_exact" not in r["confirmation"]["usage"][0]
    assert "inventory_exact" not in r["confirmation"]["portions"][0]["ingredients"][0]


def test_allocations_use_real_namespaced_allocators_without_max_arithmetic():
    from scripts.database.build_household_record_transfer import allocation_sql
    s,_=fixture();s["tables"][TARGET]["meals"][0]["meal_session_id"]=None;sql=allocation_sql(s)
    assert "next_resource_id(E'CS')" in sql and "next_resource_id(E'CA')" in sql
    assert "next_short_id(E'MS')" in sql and "next_short_id(E'ME')" in sql
    assert "max(" not in sql.lower() and "lpad" not in sql.lower()


def test_old_snapshot_contract_is_rejected():
    s,a=fixture();s.pop("identity_contract")
    with pytest.raises(ValueError,match="fresh canonical"):build(s,a,NS)


def test_sql_cas_delimiter_cannot_be_closed_by_private_source_text():
    s,a=fixture();s["tables"][SOURCE]["meals"][0]["feedback"]={"note":"$cas$'; malicious text"}
    # Keep collision feedback compatible, then inspect only emitted quoting.
    s["tables"][TARGET]["meals"][0]["feedback"]={"note":"$cas$'; malicious text"}
    sql=review_sql(s,build(s,a,NS))
    assert "DO $cas$" not in sql
    assert "$cas$''; malicious text" in sql
    assert "DO $transfer_cas_" in sql


def test_noncanonical_nonce_padding_is_rejected():
    s,a=fixture();s["tables"][SOURCE]["recommendations"][0]["request_key"]="N"+"A"*21+"B"
    with pytest.raises(ValueError,match="recommendation nonce"):build(s,a,NS)


def test_active_plan_nutrition_is_never_silently_discarded():
    s,a=fixture();s["tables"][SOURCE]["cooking_sessions"][0]["review"]["plan"]={"nutrition_per_serving":{"protein_g":10}}
    with pytest.raises(ValueError,match="preserving nutrition evidence"):build(s,a,NS)


def test_duplicate_meal_slots_rejected_before_merge():
    s,a=fixture();row=deepcopy(s["tables"][SOURCE]["meals"][0]);row["id"]="ME001999"
    s["tables"][SOURCE]["meals"].append(row)
    with pytest.raises(ValueError,match="duplicate source meal slot"):build(s,a,NS)


def test_one_source_meal_group_cannot_merge_distinct_h1_groups():
    s,a=fixture();other=deepcopy(s["tables"][SOURCE]["meals"][1]);other.update(account_id=TARGET,id="ME000002",member_id="M000003",meal_session_id="MS000003")
    s["tables"][TARGET]["meals"].append(other)
    with pytest.raises(ValueError,match="distinct H1 groups"):required_allocations(s)


def test_private_sql_literals_escape_backslash_independent_of_session_setting():
    from scripts.database.build_household_record_transfer import quote
    assert quote("\\") == "E'\\\\'"
    assert quote("'") == "E''''"


def test_copied_line_nonce_storage_decodes_to_independent_uuid_wire_and_roundtrips(monkeypatch):
    from uuid import UUID
    from app.services.cooking_storage import decode_ingredients,encode_ingredients
    from app.services.private_nonces import nonce_storage,nonce_uuid
    monkeypatch.setenv("KINI_SERVER_NONCES","n23_v1")
    s,a=fixture()
    source=s["tables"][SOURCE]["cooking_sessions"][0]
    original_wire="4176aa26-0eeb-4d5d-991e-f2de8acb2943"
    source["ingredients"]=[{"id":"L001","ingredient_id":"ingredient:beans","name":"콩","grams":400,"input":None}]
    source["review"]["line_keys"]={"L001":nonce_storage(original_wire)}
    before=deepcopy(source)
    copied=build(s,a,NS)["inserts"]["cooking_sessions"][0]
    stored=copied["review"]["line_keys"]["L001"]
    decoded=decode_ingredients(copied["ingredients"],copied["review"])
    wire=decoded[0]["id"]
    assert len(stored)==23 and stored.startswith("N")
    assert wire==str(UUID(wire))==nonce_uuid(stored) and wire!=original_wire
    assert not wire.startswith("N") and decoded[0]["quantity_g"]==400
    assert encode_ingredients(decoded,session_id=copied["id"],previous_ingredients=copied["ingredients"],
                              previous_review=copied["review"],short_ids=True)==(copied["ingredients"],copied["review"])
    assert source==before


def test_missing_recipe_is_explicitly_blocked_without_trigger_bypass():
    s,a=fixture()
    s["tables"][SOURCE]["cooking_sessions"][0]["recipe_ref"]={"id":"10000recipe:6942600"}
    s["recipe_availability"]={"10000recipe:6942600":False}
    proposal=build(s,a,NS)
    assert proposal["state"]=="BLOCKED"
    assert proposal["missing_recipe_ids"]==["10000recipe:6942600"]
    sql=review_sql(s,proposal)
    assert "household_transfer_archived_recipe_copy_blocked" in sql
    assert "DISABLE TRIGGER" not in sql and "session_replication_role" not in sql


def test_absent_availability_cannot_be_enabled_by_toggling_execution_gate():
    s,a=fixture();proposal=build(s,a,NS)
    assert proposal["native_blockers"]==["recipe_availability_unverified"]
    sql=review_sql(s,proposal).replace("VALUES(false)","VALUES(true)")
    assert "household_transfer_recipe_availability_unverified" in sql


def test_availability_covers_existing_items_in_merged_h1_meals():
    from scripts.database.build_household_record_transfer import required_recipe_ids
    s,a=fixture();s["tables"][TARGET]["meals"][0]["items"][0]["recipe_id"]="recipe:prior-h1"
    s["recipe_availability"]={}
    assert required_recipe_ids(s)==["recipe:prior-h1"]
    assert build(s,a,NS)["native_blockers"]==["recipe_availability_unverified"]


def correction_fixture():
    from scripts.database.build_household_record_transfer import PREFIXES
    s,_=fixture();old='10000recipe:wrong-historical-link'
    cooking=s['tables'][SOURCE]['cooking_sessions'][0]
    cooking.update(menu_name='preserved MFDS recipe',planned_servings=1,recipe_ref={'id':old})
    cooking['ingredients']=[{'id':'L001','ingredient_id':'ingredient:bean','name':'bean','grams':400,'input':None},
                            {'id':'L002','ingredient_id':'ingredient:salt','name':'salt','grams':None,'input':None}]
    cooking['review']['line_keys']['L002']='second-old-wire'
    candidate=s['tables'][SOURCE]['recommendations'][0]['candidates'][0]
    candidate.update(recipe_id=old,name=cooking['menu_name'],overrides=None)
    s['tables'][SOURCE]['recommendations'][0]['conditions']={'target_recipe_id':old,'excluded_catalog_recipe_ids':[old]}
    extra=deepcopy(s['tables'][SOURCE]['meals'][1])
    extra.update(id='ME001999',member_id='M000006',meal_date='2026-12-11',meal_slot='dinner',meal_session_id=None)
    extra['items'][0].update(name=cooking['menu_name'],recipe_id=old)
    extra['items'][0]['nutrition']['energy_kcal']={'amount':None,'status':'UNKNOWN'}
    s['tables'][SOURCE]['meals'].append(extra)
    s['recipe_correction_proofs']={old:{
        'target_recipe':{'id':'R000123','release_id':'RL000003','name':cooking['menu_name'],'servings':1,
                         'ingredients':[{'식자재ID':'ingredient:bean','중량_g':400},{'식자재ID':'ingredient:salt','중량_g':None}]},
        'release':{'id':'RL000003','source_code':'mfds_recipe','status':'published'},
        'registry':{'code':'mfds_recipe','rights_status':'approved'}}}
    s['recipe_availability']={'R000123':True}
    a={kind:{identifier:PREFIXES[kind]+str(900000+i).zfill(6) for i,identifier in enumerate(ids)}
       for kind,ids in required_allocations(s).items()}
    return s,a,old


def test_proven_recipe_correction_changes_only_copied_live_reference_roles():
    s,a,old=correction_fixture();before=deepcopy(s);p=build(s,a,NS)
    assert s==before and p['native_blockers']==[]
    assert p['inserts']['cooking_sessions'][0]['recipe_ref']=={'id':'R000123'}
    recommendation=p['inserts']['recommendations'][0]
    assert recommendation['candidates'][0]['recipe_id']=='R000123'
    assert recommendation['conditions']=={'target_recipe_id':'R000123','excluded_catalog_recipe_ids':['R000123']}
    copied=next(r for r in p['inserts']['meals'] if r['member_id']=='M000002')
    assert copied['items'][0]['recipe_id']=='R000123'
    assert copied['items'][0]['nutrition']['energy_kcal']=={'amount':None,'status':'UNKNOWN'}
    sql=review_sql(s,p)
    assert 'FOR SHARE OF r,l,g' in sql and 'corrected_owned_recipe_source_drift' in sql
    assert 'sources.active_data_releases' not in sql


def test_correction_rejects_wrong_identity_materials_and_unapproved_source():
    s,a,old=correction_fixture();s['recipe_correction_proofs'][old]['target_recipe']['ingredients'][0]['중량_g']=399
    with pytest.raises(ValueError,match='material identity mismatch'):build(s,a,NS)
    s,a,old=correction_fixture();s['recipe_correction_proofs'][old]['registry']['rights_status']='pending'
    with pytest.raises(ValueError,match='approved published MFDS'):build(s,a,NS)
    s,a,old=correction_fixture();s['recipe_correction_proofs'][old]['target_recipe']['name']='another recipe'
    with pytest.raises(ValueError,match='menu identity mismatch'):build(s,a,NS)


def test_preexisting_h1_item_reference_is_never_corrected_by_copy_mapping():
    s,a,old=correction_fixture()
    s['tables'][TARGET]['meals'][0]['items'][0]['recipe_id']=old
    s['recipe_availability'][old]=False
    p=build(s,a,NS)
    assert p['meal_updates'][0]['items'][0]['recipe_id']==old
    assert p['missing_recipe_ids']==[old] and p['state']=='BLOCKED'


def test_same_object_logical_meal_identity_requires_proved_owned_cooking_link():
    s,a,old=correction_fixture()
    proof=s['recipe_correction_proofs'][old]
    proof['target_recipe']['external_id']='1001'
    logical='recipe:RL000003:1001'
    s['recipe_correction_proofs'][logical]=deepcopy(proof)
    meal=next(row for row in s['tables'][SOURCE]['meals'] if row['id']=='ME001999')
    meal['items'][0]['recipe_id']=logical
    p=build(s,a,NS)
    copied=next(row for row in p['inserts']['meals'] if row['member_id']=='M000002')
    assert copied['items'][0]['recipe_id']=='R000123'
    assert meal['items'][0]['recipe_id']==logical
    meal['items'][0]['cooking_session_id']=None
    with pytest.raises(ValueError,match='proved owned cooking link'):build(s,a,NS)


@pytest.mark.skipif(not __import__("os").getenv("KINI_H1_TRANSFER_NATIVE_DSN"),
                    reason="explicit disposable cloned PostgreSQL connection required")
def test_native_clone_sql_constraints_preservation_and_retries(monkeypatch):
    _native_clone_transfer_contract(monkeypatch, expect_archived_block=False)


@pytest.mark.skipif(not __import__("os").getenv("KINI_H1_TRANSFER_NATIVE_DSN"),
                    reason="explicit disposable cloned PostgreSQL connection required")
def test_native_clone_archived_recipe_is_blocked_without_import(monkeypatch):
    _native_clone_transfer_contract(monkeypatch, expect_archived_block=True)


def _native_clone_transfer_contract(monkeypatch, *, expect_archived_block):
    """Root operator executes this in an owned clone; all row writes roll back.

    Clone name: kini_h1_transfer_native_<alphanumeric suffix>. Local-only DSN.
    nextval advances clone sequences despite rollback; never point at the source DB.
    No DSN, row bodies or original personal data are printed by this harness.
    """
    import os
    import re
    from uuid import uuid4
    psycopg=pytest.importorskip("psycopg")
    from psycopg import sql
    from app.services.postgres_repository import PostgresConnection,hybrid_row
    from app.services.lg_kini_repository import Repository
    from app.services import lg_kini_cooking as cooking
    from app.services import lg_kini_cooking_review as review
    from scripts.database.build_household_record_transfer import allocation_sql,required_recipe_ids
    info=psycopg.conninfo.conninfo_to_dict(os.environ["KINI_H1_TRANSFER_NATIVE_DSN"])
    assert info.get("host") in ("/var/run/postgresql","/tmp","127.0.0.1")
    assert str(info.get("port","5432"))=="5432"
    assert re.fullmatch(r"kini_h1_transfer_native_[a-z0-9_]+",info.get("dbname",""))
    assert not any(key in info for key in ("hostaddr","service","passfile"))
    for key,value in {"KINI_PRIVATE_STORAGE_VERSION":"compact_v2",
                      "KINI_PRIVATE_CANONICAL_IDS":"short_v1","KINI_COOKING_LINE_IDS":"short_v1",
                      "KINI_SERVER_NONCES":"n23_v1","KINI_INVENTORY_NONCES":"n23_v1",
                      "KINI_USE_OPENAI":"0"}.items():monkeypatch.setenv(key,value)

    class SavepointAdapter(PostgresConnection):
        # Production adapter commits a request; this adapter keeps the test's
        # parent transaction open while retaining real SQL and savepoint behavior.
        def __enter__(self):
            self._test_savepoint=self._connection.transaction()
            self._test_savepoint.__enter__()
            return self
        def __exit__(self,*args):
            return self._test_savepoint.__exit__(*args)

    with psycopg.connect(**info,row_factory=hybrid_row) as raw:
        assert raw.execute("SELECT current_database()").fetchone()[0]==info["dbname"]
        raw.rollback()
        with raw.transaction(force_rollback=True):
            if info.get("host")=="127.0.0.1":
                assert str(raw.execute("SELECT inet_server_addr()").fetchone()[0])=="127.0.0.1"
            if os.getenv("KINI_H1_TRANSFER_NATIVE_SET_POSTGRES")=="1":
                # Explicit root-owned isolated observer fixture only. PostgreSQL
                # itself must authorize this; no role or privilege is created.
                raw.execute("SET SESSION AUTHORIZATION postgres")
            raw.execute("SET LOCAL search_path=kini_private,public,sources,pg_catalog")
            assert raw.execute("SELECT to_regclass('kini_private.meal_sessions')").fetchone()[0] is None
            snapshot={"identity_contract":"canonical_short_n23_v1","tables":{}}
            for account in (SOURCE,TARGET):
                snapshot["tables"][account]={}
                for table in TABLES:
                    rows=raw.execute(sql.SQL("SELECT to_jsonb(t) AS row FROM kini_private.{} t WHERE account_id=%s").format(sql.Identifier(table)),(account,)).fetchall()
                    snapshot["tables"][account][table]=[r["row"] for r in rows]
            proof_path=os.getenv('KINI_H1_TRANSFER_NATIVE_RECIPE_PROOFS')
            if proof_path:
                from pathlib import Path
                import json
                snapshot['recipe_correction_proofs']=json.loads(Path(proof_path).read_text(encoding='utf-8'))
            required=required_recipe_ids(snapshot)
            current={r[0] for r in raw.execute("SELECT id FROM public.recipes WHERE id=ANY(%s)",(required,))}
            snapshot["recipe_availability"]={identifier:identifier in current for identifier in required}
            missing=set(required)-current
            if missing and not expect_archived_block:
                pytest.skip("actual source has archived recipes; success path requires a valid independent fixture, never fabricated restoration")
            if not missing and expect_archived_block:
                pytest.skip("clone has no missing historical recipe for the explicit blocked scenario")
            # Capture only digests for unrelated tables, including private voice tables.
            altered={"recommendations","cooking_sessions","meals","external_meals","external_meal_members","ai_preference_analysis"}
            names=[r[0] for r in raw.execute("SELECT tablename FROM pg_tables WHERE schemaname='kini_private' ORDER BY tablename")]
            def fingerprints(only_protected=True):
                return {name:raw.execute(sql.SQL("SELECT count(*),md5(coalesce(string_agg(md5(to_jsonb(t)::text),',' ORDER BY to_jsonb(t)::text),'')) FROM kini_private.{} t").format(sql.Identifier(name))).fetchone() for name in names if not only_protected or name not in altered}
            protected_before=fingerprints()
            pointer_before=raw.execute("SELECT md5(coalesce(jsonb_agg(to_jsonb(t) ORDER BY t.source_code)::text,'')) FROM sources.active_data_releases t").fetchone()[0]
            h2_analysis_before=raw.execute("SELECT md5(coalesce(jsonb_agg(to_jsonb(t) ORDER BY t.member_id)::text,'')) FROM kini_private.ai_preference_analysis t WHERE account_id=%s",(SOURCE,)).fetchone()[0]
            h1_analysis_before=[dict(r) for r in raw.execute("SELECT member_id,revision,learning_enabled FROM kini_private.ai_preference_analysis WHERE account_id=%s",(TARGET,))]
            allocated=raw.execute(allocation_sql(snapshot)).fetchall()
            allocations={kind:{} for kind in required_allocations(snapshot)}
            for row in allocated:allocations[row["kind"]][row["old_id"]]=row["new_id"]
            proposal=build(snapshot,allocations,str(uuid4()))
            # This checks the real final DB line-key decoder independently of
            # archived-recipe INSERT gates; no row insertion is needed.
            from psycopg.types.json import Jsonb
            for copied in proposal["inserts"]["cooking_sessions"]:
                assert raw.execute("SELECT kini_private.compact_cooking_review_valid(%s,%s,%s)",
                                   (Jsonb(copied["review"]),[line["id"] for line in copied["ingredients"]],TARGET)).fetchone()[0] is True
            body="\n".join(review_sql(snapshot,proposal).splitlines()[1:-1])
            with pytest.raises(psycopg.Error,match="household_transfer_native_review_required"):
                with raw.transaction():raw.execute(body)
            enabled=body.replace("INSERT INTO transfer_execution_gate VALUES(false);","INSERT INTO transfer_execution_gate VALUES(true);",1)
            if expect_archived_block:
                assert proposal["state"]=="BLOCKED" and proposal["missing_recipe_ids"]
                before=fingerprints(False)
                with pytest.raises(psycopg.Error,match="household_transfer_archived_recipe_copy_blocked"):
                    with raw.transaction():raw.execute(enabled)
                assert before==fingerprints(False)
                return
            raw.execute(enabled)
            assert protected_before==fingerprints()
            assert pointer_before==raw.execute("SELECT md5(coalesce(jsonb_agg(to_jsonb(t) ORDER BY t.source_code)::text,'')) FROM sources.active_data_releases t").fetchone()[0]
            assert h2_analysis_before==raw.execute("SELECT md5(coalesce(jsonb_agg(to_jsonb(t) ORDER BY t.member_id)::text,'')) FROM kini_private.ai_preference_analysis t WHERE account_id=%s",(SOURCE,)).fetchone()[0]
            for table, rows in proposal["inserts"].items():
                before_count=len(snapshot["tables"][TARGET][table])
                count=raw.execute(sql.SQL("SELECT count(*) FROM kini_private.{} WHERE account_id=%s").format(sql.Identifier(table)),(TARGET,)).fetchone()[0]
                assert count==before_count+len(rows)
            from collections import Counter
            touched=Counter(MEMBERS[r["member_id"]] for r in snapshot["tables"][SOURCE]["meals"])
            for prior in h1_analysis_before:
                if not prior["learning_enabled"]:continue
                state=raw.execute("SELECT revision,status,analysis,source_hash FROM kini_private.ai_preference_analysis WHERE account_id=%s AND member_id=%s",(TARGET,prior["member_id"])).fetchone()
                assert state["revision"]==prior["revision"]+touched[prior["member_id"]]
                if touched[prior["member_id"]]:
                    assert state["status"]=="pending" and state["analysis"]=={} and state["source_hash"] is None
            for table in TABLES:
                after=[r[0] for r in raw.execute(sql.SQL("SELECT to_jsonb(t) FROM kini_private.{} t WHERE account_id=%s").format(sql.Identifier(table)),(SOURCE,))]
                assert sorted(after,key=str)==sorted(snapshot["tables"][SOURCE][table],key=str)
            for row in proposal["meal_updates"]:
                before=next(r for r in snapshot["tables"][TARGET]["meals"] if r["id"]==row["id"])
                actual=raw.execute("SELECT items FROM kini_private.meals WHERE account_id=%s AND id=%s",(TARGET,row["id"])).fetchone()[0]
                assert actual[:len(before["items"])]==before["items"]
            # Source CAS rejects a second application before a duplicate INSERT.
            raw.execute("DROP TABLE pg_temp.transfer_execution_gate")
            with pytest.raises(psycopg.Error,match="household_transfer_source_drift"):
                with raw.transaction():raw.execute(enabled)
            repo=Repository(SavepointAdapter(raw),TARGET)
            for copied in proposal["inserts"]["cooking_sessions"]:
                identifier=copied["id"]
                before=fingerprints(False)
                if copied.get('recipe_ref',{}).get('id') in proposal['copied_recipe_reference_corrections'].values():
                    resolved=cooking.session(repo,identifier)
                    assert resolved['recipe_ref']['source']=='mfds_recipe'
                    assert resolved['recipe_ref']['version'].startswith('published:')
                    assert len(resolved['recipe_ref']['version'])<=160
                    assert isinstance(resolved['steps'],list) and resolved['steps']
                    if copied['status']=='active':
                        context=cooking.dialogue_context(repo,resolved)
                        assert context['steps'] and len(context['version'])==64
                        assert context['source']['id']==copied['recipe_ref']['id']
                        with raw.transaction():
                            raw.execute('SET SESSION AUTHORIZATION kini_voice_runtime')
                            capabilities=raw.execute('SELECT rolsuper,rolbypassrls FROM pg_roles WHERE rolname=current_user').fetchone()
                            assert capabilities['rolsuper'] is False and capabilities['rolbypassrls'] is False
                            limited_db=SavepointAdapter(raw)
                            limited_db.set_lg_scope(account_id=TARGET)
                            limited_repo=Repository(limited_db,TARGET)
                            limited=cooking.session(limited_repo,identifier)
                            limited_context=cooking.dialogue_context(limited_repo,limited)
                            assert limited_context['source']['id']==copied['recipe_ref']['id']
                            assert limited_context['steps']==context['steps']
                            # The inactive MFDS object remains unavailable to
                            # general active-catalog lookups and new starts.
                            assert limited_repo.release('mfds_recipe') is None
                            assert limited_repo.recipes(ids=[copied['recipe_ref']['id']])==[]
                            limited_db.set_lg_scope(account_id=SOURCE)
                            foreign_repo=Repository(limited_db,SOURCE)
                            assert foreign_repo.owned_cooking_recipe(identifier) is None
                            with pytest.raises(PermissionError):cooking.session(foreign_repo,identifier)
                            with pytest.raises(psycopg.Error) as scope_error:
                                with raw.transaction():
                                    raw.execute('SELECT kini_private.read_owned_cooking_recipe(%s,%s)',(TARGET,identifier))
                            assert scope_error.value.sqlstate=='42501'
                            raw.execute('SET SESSION AUTHORIZATION postgres')
                if copied["status"]=="completed":
                    with pytest.raises(ValueError):
                        review.save_review(repo,identifier,{"request_id":str(uuid4()),"context_version":"0"*64,"confirmed":True,"capture":{"phase":"review"}})
                    with pytest.raises(ValueError):
                        review.eat_review(repo,identifier,{"request_id":str(uuid4()),"confirmed":True,"eaten_at":"2026-12-14T12:00:00+09:00"})
                    with pytest.raises(ValueError):
                        cooking.complete(repo,identifier,{"confirmed":True,"eaten_at":"2026-12-14T12:00:00+09:00","items":[{"member_id":"M000001","servings":1}],"inventory_event_ids":["E000077"]})
                else:
                    assert "confirmation" not in copied["review"]
                    with pytest.raises(ValueError):
                        review.save_review(repo,identifier,{"request_id":str(uuid4()),"context_version":"0"*64,"confirmed":True,"capture":{"phase":"review"}})
                assert before==fingerprints(False)
