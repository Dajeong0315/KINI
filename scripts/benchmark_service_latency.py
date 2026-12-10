"""Read-only live latency probe; print aggregate timings, never credentials/data.

Run on the approved server as root to reuse the active service environment.
--root selects an isolated source candidate; no service/config/DB changes.
"""
import argparse
from collections import Counter, defaultdict
from contextlib import closing
from datetime import date
import json
import math
import os
from pathlib import Path
import statistics
import subprocess
import sys
import time
from urllib.parse import urlencode


def emit(value):
    print(json.dumps(value, ensure_ascii=True), flush=True)


def environment():
    pid = subprocess.check_output(['systemctl', 'show', 'kini-b', '-p', 'MainPID', '--value'], text=True).strip()
    entries = Path('/proc', pid, 'environ').read_bytes().split(b'\0')
    os.environ.update(dict(x.decode().split('=', 1) for x in entries if b'=' in x))


def authenticate(base='http://127.0.0.1:5101'):
    import requests
    credentials = json.loads(Path('/etc/kini-b/step2-demo.json').read_text())
    session = requests.Session()
    session.trust_env = False
    started = time.perf_counter()
    response = session.post(base + '/api/auth/login',
        json={key: credentials[key] for key in ('login_name', 'password')}, timeout=40)
    response.raise_for_status()
    auth = response.json()
    login_ms = (time.perf_counter() - started) * 1000
    session.headers['Authorization'] = 'Bearer ' + auth['access_token']
    household = session.get(base + '/api/households/' + auth['household_id'], timeout=40)
    household.raise_for_status()
    return session, auth, household.json(), login_ms


def endpoints(auth, household):
    member = household['members'][0]['id']
    return [
        ('status', '/api/data/status'),
        ('household', '/api/households/' + auth['household_id']),
        ('inventory', '/api/data/inventory'),
        ('inventory_menus', '/api/data/inventory/recipes'),
        ('catalog', '/api/data/catalog/recipes?limit=10&offset=0'),
        ('ingredient_search', '/api/ingredients/search?q=' + urlencode({'q': '콩'}).split('=', 1)[1]),
        ('recent_meals', '/api/meal-records?period=week&limit=3'),
        ('history', '/api/meal-records?period=week&limit=20'),
        ('nutrition', '/api/reports/nutrition?period=week'),
        ('daily_needs', '/api/reports/nutrition/needs?period=today'),
        ('weekly_report', '/api/reports/period/weekly?' + urlencode({'member_id': member, 'estimate_policy': 'reference'})),
        ('monthly_report', '/api/reports/period/monthly?' + urlencode({'member_id': member, 'estimate_policy': 'reference'})),
        ('reminders', '/api/meal-reminders'),
    ]


def summary(samples):
    values = sorted(samples)
    return {'n': len(values), 'median_ms': round(statistics.median(values), 1),
            'p95_ms': round(values[math.ceil(.95 * len(values)) - 1], 1),
            'min_ms': round(values[0], 1), 'max_ms': round(values[-1], 1)}


def http_probe(runs, base='http://127.0.0.1:5101'):
    session, auth, household, login_ms = authenticate(base)
    emit({'kind': 'login', 'ms': round(login_ms, 1)})
    paths = endpoints(auth, household)
    # Use a published recipe rather than treating an obsolete ID's 404 as speed.
    catalog = session.get(base + '/api/data/catalog/recipes?limit=1', timeout=40)
    catalog.raise_for_status()
    items = catalog.json().get('items', [])
    if items:
        from urllib.parse import quote
        paths.append(('recipe_detail', '/api/data/catalog/recipes/' + quote(str(items[0]['external_id']), safe='')))
    else:
        emit({'kind': 'unavailable', 'endpoint': 'recipe_detail', 'reason': 'empty_catalog'})
    paths.extend([
        ('catalog_summary', '/api/data/catalog/recipes?limit=10&offset=0&view=summary'),
        ('inventory_menus_summary', '/api/data/inventory/recipes?view=summary'),
    ])
    for label, path in paths:
        samples, statuses, sizes = [], [], []
        for _ in range(runs):
            started = time.perf_counter()
            try:
                response = session.get(base + path, timeout=40)
                statuses.append(response.status_code)
                sizes.append(len(response.content))
            except Exception as error:
                statuses.append(type(error).__name__)
            samples.append((time.perf_counter() - started) * 1000)
        emit({'kind': 'http', 'endpoint': label, **summary(samples), 'http': statuses,
              'bytes': sizes, 'valid': all(status == 200 for status in statuses)})


def dialogue_probe(runs, base):
    from app.services.recommendation_repository import open_db
    session, auth, household, _ = authenticate(base)
    with closing(open_db()) as db:
        db._connection.read_only = True
        db.set_lg_scope(account_id=auth['household_id'])
        row = db.execute('''SELECT id FROM kini_private.recommendations
            WHERE account_id=? ORDER BY completed_at DESC LIMIT 1''', (auth['household_id'],)).fetchone()
    if not row:
        emit({'kind':'dialogue_http','status':'no_existing_recommendation'}); return
    for case, text in (('direct','조리 시간을 20분으로 바꿔줘'),
                       ('contextual','지금 잡은 시간보다 5분만 줄여줘')):
        samples, outcomes = [], []
        for turn in range(runs + 1):
            started = time.perf_counter()
            response = session.post(base+'/api/recommendations/refine', json={
                'request_id':str(row['id']), 'text':text, 'external_dialogue_consent':True}, timeout=40)
            elapsed = (time.perf_counter()-started)*1000
            if turn:  # Prepare the persistent interpreter before comparison.
                samples.append(elapsed)
                outcomes.append({'http':response.status_code,'status':response.json().get('status')})
        emit({'kind':'dialogue_http','case':case, **summary(samples),'outcomes':outcomes})


def profile_probe(runs, include_ai=False, ai_runs=1):
    from app.services import postgres_repository as postgres
    from app.b_runtime import internal_app
    metrics = []
    original_connect = postgres.connect_postgres
    def connect():
        started = time.perf_counter()
        db = original_connect()
        metrics.append(('connect', (time.perf_counter() - started) * 1000))
        # Server-enforced read-only, across explicit commits too.
        db._connection.read_only = True
        execute = db.execute
        def observed(query, params=()):
            kind = ('public_catalog' if 'public.' in query or 'sources.' in query else
                    'authentication' if 'kini_private.accounts' in query else
                    'meals' if 'meals' in query or 'external' in query else
                    'members' if 'members' in query else 'other')
            started = time.perf_counter()
            try:
                return execute(query, params)
            finally:
                metrics.append((kind, (time.perf_counter() - started) * 1000))
        db.execute = observed
        return db
    postgres.connect_postgres = connect
    _, auth, household, _ = authenticate()
    app = internal_app(os.environ['KINI_B_AI_MODE'])
    client = app.test_client(use_cookies=False)
    headers = {'Authorization': 'Bearer ' + auth['access_token']}
    for label, path in endpoints(auth, household):
        samples, statuses, detail = [], [], []
        for _ in range(runs):
            metrics.clear()
            started = time.perf_counter()
            response = client.get(path, headers=headers)
            samples.append((time.perf_counter() - started) * 1000)
            statuses.append(response.status_code)
            buckets = defaultdict(float)
            for key, duration in metrics:
                buckets[key] += duration
            detail.append({'query_count': sum(key != 'connect' for key, _ in metrics),
                           'ms': {key: round(value, 1) for key, value in buckets.items()}})
        emit({'kind': 'profile', 'endpoint': label, **summary(samples),
              'http': statuses, 'database': detail})
    if include_ai:
        ai_probe(app, auth, household, metrics, ai_runs)


def ai_probe(app, auth, household, metrics, runs):
    from app.services.ai.runtime_inspector import OllamaPrivacyInspector
    from app.services.ai.langchain_ranker import LangChainRanker
    from app.services.lg_kini_api import Conditions
    from app.services.lg_kini_recommendations import recommend
    from app.services.lg_kini_repository import Repository
    from app.services.recommendation_repository import open_db
    stages = []
    for cls, name, label in ((OllamaPrivacyInspector, 'inspect', 'privacy'),
                             (LangChainRanker, '_invoke', 'external_ai')):
        original = getattr(cls, name)
        def observed(self, *args, _original=original, _label=label, **kwargs):
            started = time.perf_counter()
            try:
                return _original(self, *args, **kwargs)
            finally:
                stages.append((_label, (time.perf_counter() - started) * 1000))
        setattr(cls, name, observed)
    conditions = Conditions.model_validate({'household_id': auth['household_id'],
        'participant_ids': [person['id'] for person in household['members']],
        'meal_type': 'dinner', 'purchase_allowed': True, 'cook_time_limit_minutes': 30}).model_dump(mode='json')
    # Same recommendation logic and real DB/models, but no publication/save.
    for turn in range(runs):
        metrics.clear(); stages.clear()
        started = time.perf_counter()
        with app.app_context(), closing(open_db()) as db:
            db.set_lg_scope(account_id=auth['household_id'])
            result = recommend(Repository(db, auth['household_id']), conditions)
        buckets = defaultdict(float)
        for label, ms in metrics + stages:
            buckets[label] += ms
        emit({'kind': 'ai_recommendation_readonly', 'run': turn + 1,
              'elapsed_ms': round((time.perf_counter() - started) * 1000, 1),
              'status': result.get('status'), 'code': result.get('ai_error_code'),
              'candidates': len(result.get('recommendations', [])),
              'stage_ms': {key: round(value, 1) for key, value in buckets.items()}})
    dependency_probe(runs)


def dependency_probe(runs):
    stages = []
    # A public synthetic condition change tests the actual external interpreter;
    # no stored dialogue, user text, DB write or authentication bypass.
    from app.services.recommendation_refinement import local_intent
    for turn in range(runs):
        stages.clear(); started = time.perf_counter()
        try:
            value = local_intent('조리 시간을 20분으로 바꿔줘', {
                'meal_type': 'dinner', 'cook_time_limit_minutes': 30, 'purchase_allowed': True},
                [], context={'external_dialogue_consent': True})
            status = 'parsed' if value else 'empty'
        except Exception as error:
            status = type(error).__name__
        emit({'kind': 'ai_dialogue_synthetic', 'run': turn + 1, 'status': status,
              'elapsed_ms': round((time.perf_counter() - started) * 1000, 1)})
    from app.services.ai.private_ranking import prepare_payload, apply_selection
    from app.services.ai.runtime_inspector import OllamaPrivacyInspector
    from app.services.ai.langchain_ranker import LangChainRanker
    facts = dict(energy_kcal=100., protein_g=10., carbohydrate_g=5., fat_g=1., sodium_mg=20.)
    request = {'household_id':12,'participant_ids':[98],'meal_type':'dinner','purchase_allowed':False}
    for count in (1, 4):
        rules = {'status':'recommendations_available', 'profile_snapshot': [
            {'name':'synthetic-person','age':47,'height_cm':170.,'weight_kg':80.,
             'preferences':[{'kind':'strategy','value':'protein_management'}]} for _ in range(count)],
            'recommendations':[{'recipe_id':i,'name':'synthetic-menu','cook_time_minutes':15,
                'nutrition_per_serving':facts,'purchase_missing_g':0,
                'ranking_facts':{'disliked_matches':0,'recent_meals_7d':0},
                'warnings':[],'requires_confirmation':False,'data_quality':'verified'} for i in (1,2,3)]}
        started = time.perf_counter(); inspection_ms = external_ms = None
        try:
            payload = prepare_payload(request, rules, OllamaPrivacyInspector(timeout=15))
            inspection_ms = (time.perf_counter() - started) * 1000
            phase = time.perf_counter()
            selected, metadata = LangChainRanker().rank(payload)
            external_ms = (time.perf_counter() - phase) * 1000
            apply_selection(rules, payload, selected)
            status = 'validated_selection'
        except Exception as error:
            status = getattr(error,'code',type(error).__name__)
        emit({'kind':'ai_ranking_synthetic','people':count,'status':status,
              'elapsed_ms':round((time.perf_counter()-started)*1000,1),
              'inspection_ms':round(inspection_ms,1) if inspection_ms is not None else None,
              'external_ms':round(external_ms,1) if external_ms is not None else None})
    # Report AI is disabled in the production UI. Measure the provider using
    # repository-owned SYNTHETIC meal data; never enable consent or send users'
    # meal history merely to obtain a benchmark.
    from modules.report.report_ai import OpenAIReportWriter, MAX_OUTPUT_TOKENS
    from modules.report.meal_report_service import build_reports
    from modules.report.sample_data import sample_household, SAMPLE_ACCOUNT_ID
    from modules.report.sources import JsonReportSource
    from app.services.ai.call_budget import reserve
    class SyntheticWriter(OpenAIReportWriter):
        @property
        def model(self): return os.environ['OPENAI_RECOMMENDATION_MODEL']
        def write(self, kind, payload, schema, instructions):
            # Works with the older deployed writer, which has no before_send
            # hook. Reserve conservatively before any paid provider attempt.
            size = len(json.dumps({'input':payload,'schema':schema,'instructions':instructions}).encode()) + 2048
            reserve(size, MAX_OUTPUT_TOKENS, self.model)
            return super().write(kind, payload, schema, instructions)
    writer = SyntheticWriter()
    source = JsonReportSource(sample_household())
    member = source.members(SAMPLE_ACCOUNT_ID)[0]['id']
    for kind in ('weekly', 'monthly'):
        started = time.perf_counter()
        reports = build_reports(kind, source, SAMPLE_ACCOUNT_ID, member,
            today=date(2026, 12, 10), writer=writer)
        emit({'kind': 'report_ai_synthetic', 'type': kind,
              'elapsed_ms': round((time.perf_counter() - started) * 1000, 1),
              'status': reports[0]['ai']['status'], 'error': reports[0]['ai']['error']})
    from app.services.local_speech_worker import SpeechWorker
    worker = SpeechWorker()
    try:
        audio = None
        for turn in range(2):
            started = time.perf_counter()
            try:
                audio = worker.call('speak', '오늘 식사를 기록해 주세요.', timeout=15)
                status = 'audio_generated'
            except Exception as error:
                status = type(error).__name__
            emit({'kind': 'tts_synthetic', 'run': turn + 1, 'status': status,
                  'elapsed_ms': round((time.perf_counter() - started) * 1000, 1)})
        if audio:
            for turn in range(2):
                started = time.perf_counter()
                try:
                    text = worker.call('transcribe', audio, timeout=15)
                    status = 'transcribed' if isinstance(text, str) and text.strip() else 'empty'
                except Exception as error:
                    status = type(error).__name__
                emit({'kind': 'stt_synthetic', 'run': turn + 1, 'status': status,
                      'elapsed_ms': round((time.perf_counter() - started) * 1000, 1)})
    finally:
        worker.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--root', type=Path, default=Path('/opt/kini-b/current'))
    parser.add_argument('--mode', choices=('http', 'profile', 'ai', 'dependencies', 'dialogue'), default='http')
    parser.add_argument('--runs', type=int, choices=range(1, 6), default=3)
    parser.add_argument('--reuse-db', action='store_true')
    parser.add_argument('--base', default='http://127.0.0.1:5101')
    args = parser.parse_args()
    try:
        environment()
        if args.reuse_db:
            os.environ['KINI_DB_REUSE'] = '1'
        sys.path.insert(0, str(args.root.resolve()))
        if args.mode == 'http': http_probe(args.runs, args.base)
        elif args.mode == 'dependencies': dependency_probe(args.runs)
        elif args.mode == 'dialogue': dialogue_probe(args.runs, args.base)
        else: profile_probe(1 if args.mode == 'ai' else args.runs,
                            include_ai=args.mode == 'ai', ai_runs=args.runs)
    except Exception as error:
        emit({'kind': 'probe_failure', 'error_type': type(error).__name__})
        raise SystemExit(1)
