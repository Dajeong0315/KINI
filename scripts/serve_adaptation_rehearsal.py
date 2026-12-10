"""Real API/model on a disposable loopback PostgreSQL; public snapshot + fake family.

Never accepts the production DB or an existing application schema for setup.
Provider credentials/remaining approved ledger are supplied by the launcher.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import secrets
import sys
import threading
from uuid import uuid4

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))


class MemoryCache:
    def __init__(self):self.data={}
    def get(self,key):return self.data.get(key)
    def set(self,key,value,ttl):self.data[key]=value


def verification_catalog_view(catalog,bindings):
    """Explicit test-only product form bindings; never writes catalog/nutrients.

    Keep existing opaque ingredient IDs so the real inventory FK remains in
    force. The fake measured lot represents the explicitly selected product,
    not a claim that the original generic ingredient is that product.
    """
    from copy import deepcopy
    from app.services import reviewed_food_references as refs
    result=deepcopy(catalog)
    for binding in bindings:
        if set(binding)!={'ingredient_id','display_name','reference_code','reason'}:
            raise ValueError('Invalid verification product form binding')
        row=result[binding['ingredient_id']]
        row['name']=binding['display_name']
        refs.selected(row,binding['reference_code'])  # Exact registered variant only.
        row.setdefault('details',{})
        row['details']={**row['details'],'verification_form_binding':binding}
    return result


def guarded_admin(url):
    import psycopg
    info=psycopg.conninfo.conninfo_to_dict(url)
    if (info.get('host')!='127.0.0.1' or info.get('dbname')!='kini_adaptation_test'
            or not info.get('port') or info['port']=='5432'):
        raise ValueError('Only the dedicated disposable loopback DB is accepted')
    raw=psycopg.connect(url,autocommit=True)
    directory=raw.execute('SHOW data_directory').fetchone()[0]
    if not directory.startswith('/var/tmp/kini-adaptation-rehearsal-'):
        raw.close();raise ValueError('Database cluster is not a disposable adaptation cluster')
    return raw


def prepare(url,snapshot,source_external_id='2957',source_ingredient_id='ingredient:manila-clam',target_ingredient_id='ingredient:squid',bindings=()):
    import psycopg
    from psycopg.types.json import Jsonb
    from werkzeug.security import generate_password_hash
    db=guarded_admin(url)
    exists=db.execute("SELECT to_regnamespace('kini_private')").fetchone()[0] is not None
    if exists:
        if any(db.execute('SELECT count(*) FROM '+table).fetchone()[0] for table in ('kini_private.accounts','public.ingredients','sources.registry')):
            raise ValueError('Setup refuses a populated disposable database')
    else:
        for role in ('anon','authenticated','service_role','kini_app'):
            db.execute(psycopg.sql.SQL('CREATE ROLE {} NOLOGIN').format(psycopg.sql.Identifier(role)))
        for name in ('20261203060210_kini_greenfield.sql','20261203120000_kini_app_access.sql',
                     '20261204005957_kini_app_runtime_permissions.sql',
                     '20261204080908_kini_ingredient_images.sql'):
            db.execute((ROOT/'deploy/lg-kini-greenfield'/name).read_text(encoding='utf-8'))
    data=json.loads(snapshot.read_text(encoding='utf-8'));r=data['release']
    with db.transaction():
        db.execute('INSERT INTO sources.registry VALUES (%s,%s,%s,%s,%s)',
            tuple(r[k] for k in ('source_code','name','documentation_url','rights_status','rights_reference')))
        db.execute("INSERT INTO sources.releases(id,source_code,source_revision,status,published_at,import_reference) VALUES (%s,%s,%s,'published',now(),%s)",
            (r['release_id'],r['source_code'],r['source_revision'],r['import_reference']))
        db.execute('INSERT INTO sources.active_data_releases(source_code,release_id,cache_version) VALUES (%s,%s,%s)',
            (r['source_code'],r['release_id'],r['cache_version']))
        for row in data['ingredients']:
            db.execute('INSERT INTO public.ingredients(id,name,category,nutrition,details,storage_type) VALUES (%s,%s,%s,%s,%s,%s)',
                (row['id'],row['name'],row['category'],Jsonb(row['nutrition']),Jsonb(row['details']),row['storage_type']))
        for row in data['recipes']:
            db.execute("INSERT INTO sources.source_records(release_id,external_id,kind,payload_json) VALUES (%s,%s,'recipe',%s)",
                (row['release_id'],row['external_id'],Jsonb(row)))
            columns=list(row)
            values=[Jsonb(v) if isinstance(v,(dict,list)) else v for v in row.values()]
            query=psycopg.sql.SQL('INSERT INTO public.recipes ({}) VALUES ({})').format(
                psycopg.sql.SQL(',').join(map(psycopg.sql.Identifier,columns)),
                psycopg.sql.SQL(',').join(psycopg.sql.Placeholder() for _ in columns))
            db.execute(query,values)
        account,member=map(str,(uuid4(),uuid4()))
        db.execute('INSERT INTO kini_private.accounts(id,login_name,password_hash,household_name) VALUES (%s,%s,%s,%s)',
            (account,'isolated-adaptation',generate_password_hash('isolated-adaptation-only-password'),'격리 검수 합성 가구'))
        catalog=verification_catalog_view({r['id']:r for r in data['ingredients']},bindings)
        source=next(row for row in data['recipes'] if row['external_id']==source_external_id)
        if source_ingredient_id not in {i.get('식자재ID') for i in source['ingredients']}:
            raise ValueError('Requested source is absent from the public recipe')
        db.execute('INSERT INTO kini_private.members(id,account_id,name,age,allergy_status,allergies,profile) VALUES (%s,%s,%s,30,%s,%s,%s)',
            (member,account,'합성 구성원','declared',Jsonb([catalog[source_ingredient_id]['name']]),Jsonb({'habitual_servings':1})))
        ids={i.get('식자재ID') for i in source['ingredients']}|{target_ingredient_id,'ingredient:plain-water'}
        for iid in sorted(ids-{None}):
            db.execute('INSERT INTO kini_private.inventory_items(id,account_id,ingredient_id,name,quantity,unit,weight_info,received_at) VALUES (%s,%s,%s,%s,1000,%s,%s,now())',
                (uuid4(),account,iid,catalog[iid]['name'],'g',Jsonb({'status':'exact','grams':1000,'source':'isolated_synthetic_stock_fixture'})))
    db.close()
    return {'account_id':account,'member_id':member,'source_recipe_id':source['id'],
            'source_ingredient_id':source_ingredient_id,'target_ingredient_id':target_ingredient_id,
            'source_allergy':catalog[source_ingredient_id]['name'],'target_allergy':catalog[target_ingredient_id]['name'],
            'source_name':source['name'],'public_snapshot_sha256':hashlib.sha256(snapshot.read_bytes()).hexdigest()}


def serve(args):
    import psycopg
    from flask import Flask, jsonify, render_template
    from werkzeug.serving import make_server
    from app.services.postgres_repository import PostgresConnection,hybrid_row
    from app.services.ai.langchain_ranker import LangChainRanker
    from app.services.ai.runtime_inspector import OllamaPrivacyInspector
    from app.services import lg_kini_api
    url=os.environ['KINI_ADAPTATION_TEST_ADMIN_URL']
    # Binding files are consumed only by this guarded disposable harness.
    guarded_admin(url).close()
    bindings=json.loads(args.verification_form_bindings.read_text(encoding='utf-8')) if args.verification_form_bindings else []
    if not isinstance(bindings,list):raise ValueError('Invalid verification form bindings')
    state=prepare(url,args.snapshot,args.source_external_id,args.source_ingredient_id,args.target_ingredient_id,bindings) if args.setup else json.loads(args.state.read_text())
    state['verification_form_bindings']=bindings
    state.setdefault('source_ingredient_id','ingredient:manila-clam')
    state.setdefault('target_ingredient_id','ingredient:squid')
    state.setdefault('source_allergy','바지락');state.setdefault('target_allergy','오징어')
    state['verification_food_choices']=json.loads(args.food_choices)
    state['product_test_allergy']=args.product_test_allergy
    args.state.write_text(json.dumps(state,ensure_ascii=True),encoding='utf-8')
    os.environ.update(KINI_DB_CONTRACT='lg_kini_v2',KINI_B_AI_MODE='real',KINI_SESSION_SECRET=secrets.token_hex(32))
    def connect():
        raw=psycopg.connect(url,row_factory=hybrid_row)
        raw.execute('SET ROLE kini_app');raw.commit()
        return PostgresConnection(raw)
    lg_kini_api.open_db=connect
    if bindings:
        from app.services.lg_kini_repository import Repository
        original_ingredients=Repository.ingredients
        Repository.ingredients=lambda self:verification_catalog_view(original_ingredients(self),bindings)
    class BoundedPlanner(LangChainRanker):
        calls=0
        replays=0
        lock=threading.Lock()
        def _invoke(self,*a,**kw):
            if args.replay_model_result:
                # Explicit offline replay of an unedited, captured real output.
                # Match the complete public input; never patch model decisions.
                record=json.loads(args.replay_model_result.read_text(encoding='utf-8'))
                digest=hashlib.sha256(json.dumps(a[0],ensure_ascii=True,sort_keys=True).encode()).hexdigest()
                if record['request_sha256']!=digest or record['input']!=a[0]:
                    raise ValueError('recorded_public_payload_mismatch')
                with self.lock:self.replays+=1
                return record['output'],{'usage':record['usage'],'verification_mode':'captured_real_model_replay'}
            with self.lock:
                if self.calls>=args.max_calls:raise ValueError('isolated_model_call_cap')
                self.calls+=1
            outgoing=json.dumps(a[0],ensure_ascii=True,sort_keys=True)
            assert state['account_id'] not in outgoing and state['member_id'] not in outgoing
            try:value,stats=super()._invoke(*a,**kw)
            except Exception as exc:
                with self.lock:
                    with args.model_results.open('a',encoding='utf-8') as f:f.write(json.dumps({'failure_code':getattr(exc,'code','unknown'),'diagnostics':getattr(exc,'diagnostics',{})},ensure_ascii=True)+'\n')
                raise
            public={'input':a[0],'output':value,'usage':stats.get('usage'),'request_sha256':hashlib.sha256(json.dumps(a[0],ensure_ascii=True,sort_keys=True).encode()).hexdigest()}
            with self.lock:
                with args.model_results.open('a',encoding='utf-8') as f:f.write(json.dumps(public,ensure_ascii=True)+'\n')
            return value,stats
    planner=BoundedPlanner()
    app=Flask('isolated_adaptation',static_folder=str(ROOT/'app/static'),template_folder=str(ROOT/'app/templates'))
    app.register_blueprint(lg_kini_api.api)
    app.config.update(B_RULES_ONLY=True,B_PRE_COOKING_CACHE=MemoryCache(),B_RANKING_CLIENT=planner,
        B_RANKING_INSPECTOR=OllamaPrivacyInspector(timeout=10))
    app.add_url_rule('/<device>',view_func=lambda device:render_template('index.html',device_mode=device).replace('<head>','<head><script>window.KINI_DB_CONTRACT="lg_kini_v2";</script>',1))
    @app.get('/__verification/state')
    def inspection():
        return jsonify({**state,'actual_model_calls':planner.calls,'captured_model_replays':planner.replays,
            'model_mode':'captured_real_model_replay' if args.replay_model_result else 'live'})
    @app.post('/__verification/check-profiles')
    def check_profiles():
        from flask import request
        from psycopg.types.json import Jsonb
        value=request.get_json()
        if set(value) not in ({'target_conflict'},{'product_conflict'}) or any(type(v) is not bool for v in value.values()):raise ValueError()
        if 'product_conflict' in value and not state['product_test_allergy']:raise ValueError()
        allergies=[state['source_allergy']]
        if value.get('target_conflict'):allergies.append(state['target_allergy'])
        if value.get('product_conflict'):allergies.append(state['product_test_allergy'])
        db=guarded_admin(url)
        db.execute('UPDATE kini_private.members SET allergies=%s WHERE id=%s',
            (Jsonb(allergies),state['member_id']))
        db.close();return jsonify(status='updated_synthetic_profile_only')
    @app.get('/__verification/database')
    def inspect_db():
        db=guarded_admin(url)
        from psycopg.rows import dict_row
        db.row_factory=dict_row
        result={table:db.execute('SELECT * FROM kini_private.'+table).fetchall() for table in (
            'cooking_sessions','inventory_events','inventory_items','meals')}
        result['public_source']=db.execute('SELECT ingredients,cooking,servings FROM public.recipes WHERE id=%s',(state['source_recipe_id'],)).fetchone()
        public=db.execute('SELECT id,name,category,nutrition,details,storage_type FROM public.ingredients ORDER BY id').fetchall()
        result['public_ingredient_count']=len(public)
        result['public_ingredient_sha256']=hashlib.sha256(json.dumps(public,sort_keys=True,ensure_ascii=True).encode()).hexdigest()
        db.close()
        return app.response_class(json.dumps(result,ensure_ascii=True,default=str),mimetype='application/json')
    with app.test_client() as client:
        login=client.post('/api/auth/login',json={'login_name':'isolated-adaptation','password':'isolated-adaptation-only-password'})
        assert login.status_code==200,login.json
        headers={'Authorization':'Bearer '+login.json['access_token']}
        recommendation=client.post('/api/recommendations',headers=headers,json={
            'household_id':state['account_id'],'participant_ids':[state['member_id']],
            'meal_type':'dinner','purchase_allowed':True,'cook_time_limit_minutes':60,
            'inventory_recipe_external_id':state['source_recipe_id']})
        assert recommendation.status_code==201,recommendation.json
        assert recommendation.json['recommendations'],recommendation.json
        state.update(recommendation=recommendation.json,request_id=recommendation.json['request_id'],
            http_port=args.http_port,pid=os.getpid(),scope='real_public_snapshot_and_model_isolated_postgres_synthetic_household')
    args.state.write_text(json.dumps(state,ensure_ascii=True),encoding='utf-8')
    args.state.chmod(0o600)
    server=make_server('127.0.0.1',args.http_port,app,threaded=True)
    print(json.dumps({'ready':True,'port':args.http_port,'public_snapshot':state['public_snapshot_sha256']}),flush=True)
    server.serve_forever()


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--snapshot',type=Path,required=True)
    parser.add_argument('--state',type=Path,required=True)
    parser.add_argument('--model-results',type=Path,required=True)
    parser.add_argument('--http-port',type=int,required=True)
    parser.add_argument('--max-calls',type=int,default=4,choices=range(1,5))
    parser.add_argument('--setup',action='store_true')
    parser.add_argument('--source-external-id',default='2957')
    parser.add_argument('--source-ingredient-id',default='ingredient:manila-clam')
    parser.add_argument('--target-ingredient-id',default='ingredient:squid')
    parser.add_argument('--product-test-allergy',help='Optional fake-profile conflict to verify a retained product')
    parser.add_argument('--verification-form-bindings',type=Path,help='Test-only in-memory product-form bindings; no public catalog/nutrition writes')
    parser.add_argument('--food-choices',default='{"물":"water-tap-usda-173647"}',help='Verification-only name to reviewed reference code choices')
    parser.add_argument('--replay-model-result',type=Path,
        help='Explicit captured real-model replay, matched by complete public input; no paid call')
    serve(parser.parse_args())
