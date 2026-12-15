import json
import os
from pathlib import Path
import subprocess
import time
import unittest
from datetime import date
from uuid import uuid4
from scripts.scenarios.build_demo_inventory_reset import ACCOUNT,FRIDGE,baseline,literal,render_sql

ROOT=Path(__file__).resolve().parents[1]
class BaselineTests(unittest.TestCase):
    def test_scenario_stock_is_unique_and_units_are_preserved(self):
        p=baseline(date(2026,12,7));self.assertEqual(p,baseline(date(2026,12,7)))
        self.assertEqual(len(p['inventory_items']),10)
        self.assertEqual(len({s['ingredient_id'] for s in p['inventory_items']}),10)
        self.assertFalse(any(s['ingredient_id'] in ['ingredient:rice','ingredient:tofu'] for s in p['inventory_items']))
        self.assertEqual(next(s for s in p['inventory_items'] if s['name']=='계란')['quantity'],6)
        for s in p['inventory_items']:
            self.assertEqual(s['account_id'],ACCOUNT)
            if s['unit']!='g':self.assertIsNone(s['weight_info']['grams'])
        shrimp=next(s for s in p['inventory_items'] if s['name']=='손질 새우')
        self.assertEqual(shrimp['weight_info']['priority']['due_at'],'2026-12-09')
        self.assertFalse(shrimp['weight_info']['priority']['is_expiration'])

@unittest.skipUnless(os.environ.get('KINI_DUMMY_RESET_TEST_DOCKER')=='1','requires disposable PostgreSQL')
class ResetPostgresTests(unittest.TestCase):
    def sql(self,s,check=True):
        r=subprocess.run(['docker','exec','-i',self.container,'psql','-U','postgres','-X','-qAt','-v','ON_ERROR_STOP=1'],input=s.encode(),stdout=subprocess.PIPE,stderr=subprocess.PIPE)
        if check and r.returncode:self.fail(r.stderr.decode())
        return r
    def test_archive_reset_is_scoped_transactional_and_not_repeated(self):
        self.container='kini-reset-test-'+uuid4().hex[:10]
        subprocess.run(['docker','run','--detach','--rm','--name',self.container,'--network','none','-e','POSTGRES_HOST_AUTH_METHOD=trust','postgres:17-alpine'],check=True,stdout=subprocess.PIPE)
        self.addCleanup(lambda:subprocess.run(['docker','rm','--force',self.container],stdout=subprocess.PIPE,stderr=subprocess.PIPE))
        for _ in range(60):
            logs=subprocess.run(['docker','logs',self.container],stdout=subprocess.PIPE,stderr=subprocess.STDOUT).stdout
            if b'init process complete' in logs and subprocess.run(['docker','exec',self.container,'pg_isready','-U','postgres'],stdout=subprocess.PIPE,stderr=subprocess.PIPE).returncode==0:break
            time.sleep(.3)
        schema=(ROOT/'deploy/lg-kini-greenfield/20261203060210_kini_greenfield.sql').read_text(encoding='utf-8')
        self.sql('BEGIN;CREATE ROLE anon;CREATE ROLE authenticated;CREATE ROLE service_role;'+schema+'COMMIT;')
        p=baseline(date(2026,12,7));other=str(uuid4());old=str(uuid4())
        ing={r['ingredient_id']:r['name'] for r in p['inventory_items']};ing['ingredient:rice']='쌀'
        self.sql('\n'.join('INSERT INTO public.ingredients(id,name,category,nutrition) VALUES ('+','.join(literal(v) for v in [i,n,'fixture',{}])+');' for i,n in ing.items()))
        self.sql(f"INSERT INTO kini_private.accounts(id,login_name,password_hash,household_name) VALUES ('{ACCOUNT}','demo','disabled-local-fixture-no-login','[시연] 합성 가구'),('{other}','other','disabled-local-fixture-no-login','other');INSERT INTO kini_private.fridges(id,account_id,name) VALUES ('{FRIDGE}','{ACCOUNT}','기본 냉장고');INSERT INTO kini_private.members(account_id,name,age) VALUES ('{ACCOUNT}','엄마',42);INSERT INTO kini_private.inventory_items(id,account_id,ingredient_id,name,quantity,unit) VALUES ('{old}','{ACCOUNT}','ingredient:rice','백미',0,'g'),('{uuid4()}','{other}','ingredient:egg','달걀',2,'개');")
        line=[dict(id=str(uuid4()),inventory_item_id=old,before=0,delta=5,after=5,unit='g')]
        self.sql(f"SELECT kini_private.apply_inventory_event('{ACCOUNT}','{uuid4()}','{'a'*64}','stock_in','manual',NULL,{literal(line)});")
        hashes=self.sql(f"SELECT (SELECT md5(jsonb_agg(to_jsonb(i) ORDER BY i.id)::text) FROM kini_private.inventory_items i WHERE account_id='{ACCOUNT}')||'|'||(SELECT md5(jsonb_agg(to_jsonb(e) ORDER BY e.id)::text) FROM kini_private.inventory_events e WHERE account_id='{ACCOUNT}');").stdout.decode().strip().split('|')
        sql=render_sql(p,*hashes);self.sql(sql)
        self.assertEqual(self.sql(f"SELECT count(*) FROM kini_private.inventory_items WHERE account_id='{ACCOUNT}';").stdout.strip(),b'10')
        self.assertEqual(self.sql(f"SELECT quantity FROM kini_private.inventory_items WHERE account_id='{other}';").stdout.strip(),b'2')
        self.assertEqual(self.sql(f"SELECT count(*) FROM kini_private.inventory_events WHERE account_id='{ACCOUNT}';").stdout.strip(),b'1')
        self.assertEqual(self.sql(f"SELECT jsonb_array_length(details->'archived_inventory_events') FROM kini_private.operation_logs WHERE id='{p['reset_id']}';").stdout.strip(),b'1')
        self.assertEqual(self.sql("SELECT tgenabled FROM pg_trigger WHERE tgrelid='kini_private.inventory_events'::regclass AND tgname='protect_history';").stdout.strip(),b'O')
        retry=self.sql(sql,check=False);self.assertNotEqual(retry.returncode,0);self.assertIn(b'dummy_reset_already_applied_no_changes',retry.stderr)
        # Failure after taking locks leaves the baseline and the deletion guard intact.
        self.assertEqual(self.sql(f"SELECT count(*) FROM kini_private.inventory_items WHERE account_id='{ACCOUNT}';").stdout.strip(),b'10')

if __name__=='__main__':unittest.main()
