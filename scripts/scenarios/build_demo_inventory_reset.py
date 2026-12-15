"""Prepare one-account dummy inventory reset SQL. Does not connect to a database."""
import argparse
from datetime import date, datetime, timedelta
import hashlib
import json
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

ACCOUNT = '33440d7e-3de8-47ea-816b-db3c5f887a19'
FRIDGE = 'f5dc893a-12ca-4e46-ab31-8104f66066d5'
def ident(key): return str(uuid5(NAMESPACE_URL, 'kini:notion-stock-reset-v1:'+key))
def literal(value):
    if value is None:return 'NULL'
    if isinstance(value,bool):return 'true' if value else 'false'
    if isinstance(value,(int,float)):return str(value)
    if isinstance(value,(dict,list)):return literal(json.dumps(value,ensure_ascii=False,separators=(',',':')))+'::jsonb'
    return "'"+str(value).replace("'","''")+"'"

def baseline(as_of):
    rows=[]
    for key,name,i,q,u,days,storage,grams in [
        ('egg','계란','ingredient:egg',6,'개',3,'냉장실',None),
        ('milk','우유','ingredient:milk',1,'팩',2,'냉장실',None),
        ('broccoli','브로콜리','ingredient:broccoli',1,'개',7,'채소칸',None),
        ('onion','양파','ingredient:onion',2,'개',4,'채소칸',None),
        ('mushroom','버섯','ingredient:mushroom',1,'팩',2,'채소칸',None),
        ('carrot','당근','ingredient:carrot',2,'개',4,'채소칸',None),
        ('cheese','치즈','ingredient:cheese',1,'팩',3,'냉장실',None),
        ('chicken','닭가슴살','ingredient:kini:b0dc3cb4069fa6be5aa97cb618fa3980',200,'g',2,'냉동실',200),
        ('shrimp','손질 새우','ingredient:shrimp',200,'g',2,'냉동실',200),
        ('noodles','두부면','ingredient:recipe:1debe7e2e2658e7a521c823f55850f20',1,'팩',1,'냉장실',None),
    ]:
        wi={'status':'estimated' if grams is not None else 'unknown','grams':grams,'source':'notion_dummy_baseline_v1','synthetic':True,'original_quantity':q,'original_unit':u,'storage_type':'opaque_container' if key=='shrimp' else 'packaged' if u=='팩' or key in ['egg','chicken'] else 'visible','location_status':'냉장고 안','input_method':'pre_registered','received_at_is_synthetic':True}
        if key=='shrimp':wi.update(container_id=ident('container:shrimp'),priority={'status':'PRIORITY','reason':'USER_REQUEST','due_at':str(as_of+timedelta(days=2)),'note':'2일 안에 사용','is_expiration':False})
        if key=='broccoli':wi['priority']={'status':'PRIORITY','reason':'STORAGE_ELAPSED','due_at':None,'is_food_safety_assessment':False,'threshold_is_synthetic':True}
        rows.append(dict(id=ident(str(as_of)+':'+key),account_id=ACCOUNT,fridge_id=FRIDGE,ingredient_id=i,name=name,quantity=q,unit=u,weight_info=wi,storage_location=storage,received_at=str(as_of-timedelta(days=days))+'T09:00:00+09:00',expires_on=None,opened_at=None))
    return {'version':'notion_dummy_baseline_v1','as_of':str(as_of),'account_id':ACCOUNT,'fridge_id':FRIDGE,'synthetic':True,'reset_id':ident('reset:'+str(as_of)),'inventory_items':rows,'not_preloaded':['백미','두부','삼겹살'],'scope':'current inventory only; existing recommendations, cooking and meals retained; old inventory journals archived in reset operation log'}

def render_sql(plan,stock_hash,event_hash):
    if any(len(x)!=32 or any(c not in '0123456789abcdef' for c in x) for x in [stock_hash,event_hash]):raise ValueError('expected md5 hashes required')
    rows=plan['inventory_items'];reset=plan['reset_id'];journal=ident(reset+':opening-event')
    lines=[dict(id=ident(reset+':line:'+r['id']),inventory_item_id=r['id'],ingredient_id=r['ingredient_id'],name=r['name'],before=0,delta=r['quantity'],after=r['quantity'],unit=r['unit'],action='dummy_initial_stock',fixture_version=plan['version']) for r in rows]
    payload=hashlib.sha256(json.dumps(lines,ensure_ascii=False,sort_keys=True).encode()).hexdigest()
    insert=[]
    for r in rows:
        values=[r['id'],r['account_id'],r['fridge_id'],r['ingredient_id'],r['name'],0,r['unit'],{'status':'unknown','grams':None},r['storage_location'],r['received_at']]
        insert.append('INSERT INTO kini_private.inventory_items(id,account_id,fridge_id,ingredient_id,name,quantity,unit,weight_info,storage_location,received_at) VALUES ('+','.join(literal(v) for v in values)+');')
    updates=['UPDATE kini_private.inventory_items SET weight_info='+literal(r['weight_info'])+' WHERE account_id='+literal(ACCOUNT)+' AND id='+literal(r['id'])+';' for r in rows]
    return f"""-- Explicitly authorized dummy reset, scoped to one existing demonstration household.
-- No public catalog, profile, credentials, recommendation, cooking or meal rows are changed.
-- Prior stock and journal rows are archived inside the reset operation log before removal.
BEGIN;
SET LOCAL lock_timeout='10s';
SET LOCAL statement_timeout='30s';
SELECT pg_advisory_xact_lock(hashtextextended('{ACCOUNT}',81202));
LOCK TABLE kini_private.inventory_items,kini_private.inventory_events IN SHARE ROW EXCLUSIVE MODE;
CREATE TEMP TABLE inventory_reset_control(other_stock_hash text,profile_hash text,public_counts jsonb,old_stock_count bigint,old_event_count bigint) ON COMMIT DROP;
INSERT INTO inventory_reset_control SELECT
 (SELECT md5(coalesce(jsonb_agg(to_jsonb(i) ORDER BY i.id),'[]'::jsonb)::text) FROM kini_private.inventory_items i WHERE account_id<>'{ACCOUNT}'),
 (SELECT md5(coalesce(jsonb_agg(to_jsonb(m) ORDER BY m.id),'[]'::jsonb)::text) FROM kini_private.members m),
 jsonb_build_object('ingredients',(SELECT count(*) FROM public.ingredients),'recipes',(SELECT count(*) FROM public.recipes)),
 (SELECT count(*) FROM kini_private.inventory_items WHERE account_id='{ACCOUNT}'),
 (SELECT count(*) FROM kini_private.inventory_events WHERE account_id='{ACCOUNT}');
DO $guard$
BEGIN
 IF NOT EXISTS(SELECT 1 FROM kini_private.accounts WHERE id='{ACCOUNT}' AND household_name='[시연] 합성 가구') OR NOT EXISTS(SELECT 1 FROM kini_private.fridges WHERE id='{FRIDGE}' AND account_id='{ACCOUNT}') THEN RAISE EXCEPTION 'unexpected_reset_household'; END IF;
 IF EXISTS(SELECT 1 FROM kini_private.operation_logs WHERE id='{reset}') THEN RAISE EXCEPTION 'dummy_reset_already_applied_no_changes'; END IF;
 IF (SELECT md5(coalesce(jsonb_agg(to_jsonb(i) ORDER BY i.id),'[]'::jsonb)::text) FROM kini_private.inventory_items i WHERE account_id='{ACCOUNT}')<>'{stock_hash}' THEN RAISE EXCEPTION 'stock_changed_since_backup'; END IF;
 IF (SELECT md5(coalesce(jsonb_agg(to_jsonb(e) ORDER BY e.id),'[]'::jsonb)::text) FROM kini_private.inventory_events e WHERE account_id='{ACCOUNT}')<>'{event_hash}' THEN RAISE EXCEPTION 'journal_changed_since_backup'; END IF;
END $guard$;
INSERT INTO kini_private.operation_logs(id,account_id,category,event_name,correlation_id,dedupe_key,status,details)
SELECT '{reset}','{ACCOUNT}','migration','dummy_inventory_reset','{reset}','{reset}','success',jsonb_build_object(
 'reset_version','{plan['version']}','as_of','{plan['as_of']}','synthetic',true,'old_stock_hash','{stock_hash}','old_event_hash','{event_hash}',
 'archived_inventory_items',(SELECT coalesce(jsonb_agg(to_jsonb(i) ORDER BY i.id),'[]'::jsonb) FROM kini_private.inventory_items i WHERE account_id='{ACCOUNT}'),
 'archived_inventory_events',(SELECT coalesce(jsonb_agg(to_jsonb(e) ORDER BY e.id),'[]'::jsonb) FROM kini_private.inventory_events e WHERE account_id='{ACCOUNT}'),
 'new_inventory_ids',{literal([r['id'] for r in rows])},'future_scenario_not_executed',true);
-- Administrative fixture reset: temporarily bypass ONLY the journal deletion guard.
-- The transaction restores it before commit; rollback also restores the original trigger state.
ALTER TABLE kini_private.inventory_events DISABLE TRIGGER protect_history;
DELETE FROM kini_private.inventory_events WHERE account_id='{ACCOUNT}';
ALTER TABLE kini_private.inventory_events ENABLE TRIGGER protect_history;
DELETE FROM kini_private.inventory_items WHERE account_id='{ACCOUNT}';
{chr(10).join(insert)}
SELECT kini_private.apply_inventory_event('{ACCOUNT}','{journal}','{payload}','stock_in','migration',NULL,{literal(lines)});
{chr(10).join(updates)}
DO $verify$
DECLARE c inventory_reset_control%ROWTYPE;
BEGIN
 SELECT * INTO c FROM inventory_reset_control;
 IF (SELECT count(*) FROM kini_private.inventory_items WHERE account_id='{ACCOUNT}')<>10 OR (SELECT count(DISTINCT ingredient_id) FROM kini_private.inventory_items WHERE account_id='{ACCOUNT}')<>10 OR EXISTS(SELECT 1 FROM kini_private.inventory_items WHERE account_id='{ACCOUNT}' AND (quantity<=0 OR ingredient_id='ingredient:rice')) THEN RAISE EXCEPTION 'unexpected_new_stock'; END IF;
 IF (SELECT count(*) FROM kini_private.inventory_events WHERE account_id='{ACCOUNT}')<>1 THEN RAISE EXCEPTION 'unexpected_new_journal'; END IF;
 IF (SELECT md5(coalesce(jsonb_agg(to_jsonb(i) ORDER BY i.id),'[]'::jsonb)::text) FROM kini_private.inventory_items i WHERE account_id<>'{ACCOUNT}')<>c.other_stock_hash OR (SELECT md5(coalesce(jsonb_agg(to_jsonb(m) ORDER BY m.id),'[]'::jsonb)::text) FROM kini_private.members m)<>c.profile_hash THEN RAISE EXCEPTION 'unrelated_household_or_profiles_changed'; END IF;
 IF jsonb_build_object('ingredients',(SELECT count(*) FROM public.ingredients),'recipes',(SELECT count(*) FROM public.recipes))<>c.public_counts THEN RAISE EXCEPTION 'public_catalog_changed'; END IF;
 IF EXISTS(SELECT 1 FROM pg_trigger WHERE tgrelid='kini_private.inventory_events'::regclass AND tgname='protect_history' AND tgenabled<>'O') THEN RAISE EXCEPTION 'journal_guard_not_restored'; END IF;
END $verify$;
SELECT jsonb_build_object('reset_id','{reset}','inventory_rows',10,'new_opening_events',1,'archived_stock_rows',old_stock_count,'archived_events',old_event_count,'other_household_unchanged',true,'profiles_unchanged',true) AS result FROM inventory_reset_control;
COMMIT;
"""

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--date',required=True,type=date.fromisoformat);p.add_argument('--backup',required=True,type=Path);p.add_argument('--output',required=True,type=Path);a=p.parse_args()
    backup=json.loads(a.backup.read_text(encoding='utf-8'));plan=baseline(a.date)
    a.output.parent.mkdir(parents=True,exist_ok=True);a.output.write_text(render_sql(plan,backup['stock_hash'],backup['event_hash']),encoding='utf-8')
    Path(str(a.output)+'.fixture.json').write_text(json.dumps(plan,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({'reset_id':plan['reset_id'],'rows':len(plan['inventory_items']),'sql':str(a.output)},ensure_ascii=False))
