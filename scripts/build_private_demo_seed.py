"""Build an isolated, visibly fake example household across all eight v2 tables."""
from pathlib import Path
import argparse
import hashlib
import json
from werkzeug.security import generate_password_hash

ROOT=Path(__file__).resolve().parents[1]
LABEL='가짜·시연용'
ACCOUNT='00000000-0000-4000-8000-00000000d001'
MEMBER='00000000-0000-4000-8000-00000000d002'
STOCK='00000000-0000-4000-8000-00000000d003'
RECOMMENDATION='00000000-0000-4000-8000-00000000d004'
COOKING='00000000-0000-4000-8000-00000000d005'
MEAL='00000000-0000-4000-8000-00000000d006'
CANDIDATE='00000000-0000-4000-8000-00000000d007'
RECIPE={'source':'FAKE_DEMO_ONLY','id':'fake-tofu-soup','version':'fake-example-v1'}

def literal(value):
    return "'"+str(value).replace("'","''")+"'"

def js(value):
    return literal(json.dumps(value,ensure_ascii=False,separators=(',',':')))+'::jsonb'

def build(*, add_labels=True):
    # A disabled illustrative account, not a new way to access existing data.
    password_hash=generate_password_hash('demo1234')
    parts=["BEGIN; SET LOCAL lock_timeout='5s'; SET LOCAL statement_timeout='30s'; SET LOCAL timezone='Asia/Seoul'; SELECT pg_advisory_xact_lock(1263095369,81203);"]
    parts.append("DO $$ BEGIN IF to_regclass('kini_private.accounts') IS NULL THEN RAISE EXCEPTION 'v2_required'; END IF; IF EXISTS(SELECT 1 FROM kini_private.accounts WHERE lower(login_name)='demo') THEN RAISE EXCEPTION 'demo_login_already_exists_no_changes_applied'; END IF; END $$;")
    parts.append("""CREATE TEMP TABLE demo_original_fingerprints(table_name text PRIMARY KEY,row_count bigint,fingerprint text) ON COMMIT DROP;
DO $$ DECLARE t text; BEGIN
 FOREACH t IN ARRAY ARRAY['accounts','members','inventory_items','inventory_events','recommendations','cooking_sessions','meals','operation_logs'] LOOP
  EXECUTE format('LOCK TABLE kini_private.%I IN SHARE ROW EXCLUSIVE MODE',t);
  EXECUTE format('INSERT INTO demo_original_fingerprints SELECT %L,count(*),md5(coalesce(string_agg((to_jsonb(x)-''data_label'')::text,'''' ORDER BY id),'''')) FROM kini_private.%I x',t,t);
 END LOOP;
END $$;""")
    if add_labels:
        parts.append((ROOT/'app/db/private_v2/demo_labels.sql').read_text(encoding='utf-8'))
    parts.append('SET LOCAL search_path=kini_private,pg_catalog;')
    parts.append(f"""INSERT INTO accounts(id,login_name,password_hash,household_name,settings,active,data_label)
 VALUES('{ACCOUNT}','demo',{literal(password_hash)},'[가짜·시연용] 예시 가정',
 {js({'설명':'테이블 구조 설명을 위한 가짜 계정','실제 로그인':'비활성'})},false,{literal(LABEL)});""")
    parts.append(f"""INSERT INTO members(id,account_id,name,age,allergy_status,preferences,data_label)
 VALUES('{MEMBER}','{ACCOUNT}','[가짜·시연용] 가족1',30,'none',
 {js({'food':[{'kind':'like','value':'두부'}]})},{literal(LABEL)});""")
    parts.append(f"""INSERT INTO inventory_items(id,account_id,name,quantity,unit,storage_location,data_label)
 VALUES('{STOCK}','{ACCOUNT}','[가짜·시연용] 두부',0,'팩','냉장',{literal(LABEL)});""")
    incoming=[{'id':'00000000-0000-4000-8000-00000000d010','inventory_item_id':STOCK,
               'name':'[가짜·시연용] 두부 입고','delta':2,'unit':'팩','before':0,'after':2}]
    parts.append(f"""INSERT INTO inventory_events(id,account_id,request_key,payload_hash,event_type,source,status,items,applied_at,data_label)
 VALUES('00000000-0000-4000-8000-00000000d011','{ACCOUNT}','00000000-0000-4000-8000-00000000d012',
 '{hashlib.sha256(json.dumps(incoming,sort_keys=True).encode()).hexdigest()}',
 'stock_in','manual','applied',{js(incoming)},now(),{literal(LABEL)});""")
    candidates=[{'id':CANDIDATE,'rank':1,'name':'[가짜·시연용] 두부국','recipe_ref':RECIPE,'reason':'가짜 가족이 좋아하는 두부로 만든 설명용 추천'}]
    parts.append(f"""INSERT INTO recommendations(id,account_id,request_key,participant_ids,conditions,candidates,selected_candidate_id,status,completed_at,data_label)
 VALUES('{RECOMMENDATION}','{ACCOUNT}','00000000-0000-4000-8000-00000000d013',
 {js([MEMBER])},{js({'설명':'[가짜·시연용] 냉장고 두부로 메뉴 추천','최대 조리시간_분':20})},
 {js(candidates)},'{CANDIDATE}','completed',now(),{literal(LABEL)});""")
    ingredients=[{'id':'00000000-0000-4000-8000-00000000d014','name':'[가짜·시연용] 두부','quantity':1,'unit':'팩'}]
    parts.append(f"""INSERT INTO cooking_sessions(id,account_id,recommendation_id,recipe_ref,menu_name,planned_servings,ingredients,status,completed_at,data_label)
 VALUES('{COOKING}','{ACCOUNT}','{RECOMMENDATION}',{js(RECIPE)},'[가짜·시연용] 두부국',2,
 {js(ingredients)},'completed',now(),{literal(LABEL)});""")
    outgoing=[{'id':'00000000-0000-4000-8000-00000000d015','inventory_item_id':STOCK,
               'name':'[가짜·시연용] 두부 조리 차감','delta':-1,'unit':'팩','before':2,'after':1}]
    parts.append(f"""INSERT INTO inventory_events(id,account_id,request_key,payload_hash,event_type,source,status,cooking_session_id,items,applied_at,data_label)
 VALUES('00000000-0000-4000-8000-00000000d016','{ACCOUNT}','00000000-0000-4000-8000-00000000d017',
 '{hashlib.sha256(json.dumps(outgoing,sort_keys=True).encode()).hexdigest()}',
 'cooking','cooking','applied','{COOKING}',{js(outgoing)},now(),{literal(LABEL)});""")
    nutrients={k:{'status':'pending','amount':None,'unit':'kcal' if k=='energy_kcal' else 'mg' if k=='sodium_mg' else 'g',
                  'reason':'가짜 예시이므로 실제 영양값 없음'}
               for k in ['energy_kcal','protein_g','carbohydrate_g','fat_g','sodium_mg','sugar_g']}
    meal_items=[{'id':'00000000-0000-4000-8000-00000000d018','name':'[가짜·시연용] 두부국',
                 'quantity':1,'quantity_type':'servings','recipe_ref':RECIPE,'cooking_session_id':COOKING,'nutrition':nutrients}]
    parts.append(f"""INSERT INTO meals(id,account_id,member_id,meal_date,meal_slot,status,items,feedback,save_request_key,payload_hash,confirmed_at,data_label)
 VALUES('{MEAL}','{ACCOUNT}','{MEMBER}','2026-12-02','lunch','confirmed',{js(meal_items)},
 {js({'설명':'[가짜·시연용] 식사 기록 예시','맛':'좋아요','member_id':MEMBER})},
 '00000000-0000-4000-8000-00000000d019','{hashlib.sha256(json.dumps(meal_items,sort_keys=True).encode()).hexdigest()}',now(),{literal(LABEL)});""")
    parts.append(f"""INSERT INTO operation_logs(account_id,member_id,category,event_name,status,details,data_label)
 VALUES('{ACCOUNT}','{MEMBER}','workflow','demo_meal_saved','success',
 {js({'설명':'[가짜·시연용] 추천부터 식사 저장까지의 흐름 예시','실제 AI 호출':False,'실제 식사 기록':False,'meal_id':MEAL})},{literal(LABEL)});""")
    parts.append("NOTIFY pgrst,'reload schema';")
    parts.append("""DO $$ DECLARE t record; n bigint; h text; BEGIN
 FOR t IN SELECT * FROM demo_original_fingerprints LOOP
  EXECUTE format('SELECT count(*),md5(coalesce(string_agg((to_jsonb(x)-''data_label'')::text,'''' ORDER BY id),'''')) FROM kini_private.%I x WHERE data_label<>%L',t.table_name,'가짜·시연용') INTO n,h;
  IF n<>t.row_count OR h<>t.fingerprint THEN RAISE EXCEPTION 'original_data_must_remain_unchanged'; END IF;
  EXECUTE format('SELECT count(*) FROM kini_private.%I WHERE data_label=%L',t.table_name,'가짜·시연용') INTO n;
  IF n<1 THEN RAISE EXCEPTION 'each_table_requires_visible_demo_row'; END IF;
 END LOOP;
END $$;""")
    parts.append("SELECT 'fake_demo_flow_created' AS status, '[가짜·시연용]' AS label, '두부 2팩 입고 → 추천 → 조리 1팩 차감 → 식사 기록 → 재고 1팩' AS example;")
    parts.append('COMMIT;')
    return '\n'.join(parts)+'\n'

if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args()
    args.output.parent.mkdir(parents=True,exist_ok=True)
    args.output.write_text(build(),encoding='utf-8')
    print('Built disabled, visibly fake household example:',args.output)
