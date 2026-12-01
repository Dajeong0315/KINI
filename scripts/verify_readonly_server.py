"""Isolated loopback E2E harness, never a production authentication option.

Real Supabase and AI dependencies; a transient SQL session binds an ephemeral
token to an existing active account/membership without INSERTing auth_sessions.
All connections are server-enforced read-only. No login/password check is claimed.
Enable only in a throwaway directory using a generated sitecustomize.py.
"""
import hashlib
import json
import os
from pathlib import Path
import secrets
import time

SQL_METRICS=[]


def event(kind,**facts):
    path=Path(os.environ['KINI_E2E_EVENT_FILE'])
    with path.open('a',encoding='utf-8') as stream:
        stream.write(json.dumps({'kind':kind,**facts})+'\n')


def install_readonly_hooks():
    if os.getenv('KINI_E2E_READONLY')!='1': raise RuntimeError('isolated_e2e_only')
    from app.services import postgres_repository as repository
    original=repository.connect_postgres
    if not os.getenv('KINI_E2E_TOKEN'):
        db=original()
        try:
            db.execute('SET TRANSACTION READ ONLY')
            row=db.execute('''SELECT h.account_id,h.household_id FROM account_households h
                JOIN local_accounts a ON a.id=h.account_id WHERE a.active=TRUE
                ORDER BY (SELECT COUNT(*) FROM members m WHERE m.household_id=h.household_id) DESC,h.household_id LIMIT 1''').fetchone()
            if not row: raise RuntimeError('existing_account_scope_required')
            os.environ.update(KINI_E2E_ACCOUNT=str(row['account_id']),KINI_E2E_HOUSEHOLD=str(row['household_id']),
                KINI_E2E_TOKEN=secrets.token_urlsafe(32),KINI_E2E_EXPIRES=str(int(time.time())+3600))
        finally: db.rollback(); db.close()
    def connect():
        db=original(); execute=db.execute
        execute('SET default_transaction_read_only=on')
        execute('SET TRANSACTION READ ONLY')
        def readonly_execute(query,params=()):
            start=time.monotonic()
            kind=('auth' if 'auth_sessions' in query else 'corpus' if 'SELECT external_id,name,ingredients_text' in query
                else 'profile' if any(t in query for t in ('member_preferences','member_allergies','member_health_constraints','member_nutrition_targets','nutrition_intakes'))
                else 'catalog' if 'public.' in query else 'other')
            if 'FROM auth_sessions s' in query:
                query=query.replace('FROM auth_sessions s','''FROM (SELECT ?::text AS token_hash,
                    a0.id AS account_id,?::bigint AS household_id,?::bigint AS expires_at,
                    NULL::bigint AS revoked_at FROM local_accounts a0 WHERE a0.id::text=?) s''')
                params=(hashlib.sha256(os.environ['KINI_E2E_TOKEN'].encode()).hexdigest(),
                    int(os.environ['KINI_E2E_HOUSEHOLD']),int(os.environ['KINI_E2E_EXPIRES']),
                    os.environ['KINI_E2E_ACCOUNT'],*params)
            try: return execute(query,params)
            except Exception as exc:
                event('database_error',error_type=type(exc).__name__,sqlstate=getattr(exc,'sqlstate',None))
                raise
            finally:SQL_METRICS.append((kind,round((time.monotonic()-start)*1000)))
        db.execute=readonly_execute
        return db
    repository.connect_postgres=connect
    from app import b_runtime
    internal=b_runtime.internal_app
    def observed_internal(mode):
        app=internal(mode)
        from flask import request
        @app.after_request
        def timings(response):
            body=request.get_json(silent=True) or {}
            event('request_metrics',path=request.path,stage=body.get('stage'),http=response.status_code,
                sql_count=len(SQL_METRICS),sql_ms=sum(ms for _,ms in SQL_METRICS),
                query_counts={kind:sum(k==kind for k,_ in SQL_METRICS) for kind in {k for k,_ in SQL_METRICS}})
            return response
        from app.services.ai.runtime_inspector import OllamaPrivacyInspector
        from app.services.ai.langchain_ranker import LangChainRanker
        class Inspector(OllamaPrivacyInspector):
            def inspect(self,payload):
                start=time.monotonic()
                event('inspection_input',schema=payload.get('schema_version'),
                    bytes=len(json.dumps(payload,ensure_ascii=False).encode()))
                try:
                    result=super().inspect(payload)
                    event('inspection',accepted=result is True,elapsed_ms=round((time.monotonic()-start)*1000),
                        model_was_loaded=getattr(self,'was_loaded',None))
                    return result
                except Exception as exc:
                    event('inspection_error',error_type=type(exc).__name__)
                    raise
        class Planner(LangChainRanker):
            def substitution_search_plan(self,payload):
                value,stats=super().substitution_search_plan(payload)
                from app.services.recipe_combinations import parse_ingredients,canonical
                text=payload['meal']['ingredients_text']
                anchor=value.get('retained_core_term')
                event('plan_validation',source_literal=value['source_term'] in text,
                    dish_literal=value['dish_term'] is None or value['dish_term'] in payload['meal']['recipe_title'],
                    anchor_literal=anchor is None or anchor in text,
                    anchor_parsed=anchor is None or canonical(anchor) in parse_ingredients(text).names)
                return value,stats
            def _invoke(self,*args,**kwargs):
                start=time.monotonic()
                try:
                    result=super()._invoke(*args,**kwargs)
                    event('openai',elapsed_ms=round((time.monotonic()-start)*1000),schema_hash=result[1].get('schema_hash'))
                    return result
                except Exception as exc:
                    event('openai_error',error_type=type(exc).__name__,code=getattr(exc,'code',None),
                        diagnostics=getattr(exc,'diagnostics',{}))
                    raise
        app.config.update(B_RANKING_INSPECTOR=Inspector(timeout=10),B_RANKING_CLIENT=Planner())
        from app.services import substitution_discovery
        original_discover=substitution_discovery.discover
        def diagnosed_discover(*args,**kwargs):
            try:return original_discover(*args,**kwargs)
            except Exception as exc:
                allowed={'invented_search_plan_term','private_meal_payload_rejected','meal_inspector_rejected',
                    'invalid_public_food','preparation_cache_unavailable','privacy_inspection_rejected'}
                event('discovery_error',error_type=type(exc).__name__,code=str(exc) if str(exc) in allowed else None)
                raise
        substitution_discovery.discover=diagnosed_discover
        from app.services import family_meals
        original_adjustments=family_meals.adjustments
        def diagnosed_adjustments(*args,**kwargs):
            try:return original_adjustments(*args,**kwargs)
            except Exception as exc:
                import re
                code=str(exc)
                event('family_error',error_type=type(exc).__name__,
                    code=code if re.fullmatch(r'[a-z_]{1,80}',code) else None)
                raise
        family_meals.adjustments=diagnosed_adjustments
        return app
    b_runtime.internal_app=observed_internal


def run():
    from flask import jsonify,request
    from app.b_runtime import create_app
    app=create_app()
    @app.before_request
    def read_paths_only():
        if request.method not in {'GET','HEAD'} and request.path not in {
                '/api/meal-plans/adjustments','/api/meal-plans/substitutions','/api/meal-plans/substitutions/preview'}:
            return jsonify(error='읽기 전용 검증에서는 저장하지 않습니다.'),409
    @app.get('/__verification__/session')
    def bootstrap():
        response=jsonify(household_id=int(os.environ['KINI_E2E_HOUSEHOLD']),
            auth_mode='transient_sql_session',supabase_read_only=True)
        response.set_cookie('kini_household_session',os.environ['KINI_E2E_TOKEN'],
            path='/api/auth',httponly=True,samesite='Strict')
        return response
    @app.get('/__verification__/catalog-page')
    def catalog_page():
        from app.services.postgres_repository import connect_postgres
        from app.services.public_catalog import service
        db=connect_postgres()
        try:
            pointer=service()._pointer(db,'mfds_recipe')
            before=db.execute('SELECT COUNT(*) FROM public.recipes WHERE release_id=? AND external_id<?',
                (pointer['release_id'],'510')).fetchone()[0]
            return jsonify(offset=before)
        finally:db.rollback();db.close()
    import logging
    logging.getLogger('werkzeug').disabled=True
    app.run(host='127.0.0.1',port=15123,threaded=True,use_reloader=False)


if __name__=='__main__': run()
