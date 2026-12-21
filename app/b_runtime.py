"""Isolated B WSGI entrypoint; does not import app.main or load .env.

One Gunicorn worker is required: its admission gate serializes model inference.
Requests have wall deadlines; explicitly enabled read/refinement workers may
reuse app processes while rechecking authentication for every request.
"""
from contextlib import closing
from hashlib import sha256
import json
import logging
import multiprocessing as mp
import os
from pathlib import Path
import re
import sqlite3
import threading
import time

from flask import Flask, jsonify, request, render_template

from .services.ingredient_images import ingredient_images
from .thinq_demo import thinq_demo

MODES = {'synthetic-fake', 'synthetic-ollama', 'real', 'rules-only'}
READY_TIMEOUT_SECONDS = 30
INSPECTOR_SETUP_SECONDS = 25
VOICE_TRANSCRIBE_PATH = '/api/recommendations/transcribe'
VOICE_SPEECH_PATH = '/api/recommendations/speech'
VOICE_MAX_BYTES = 2*1024*1024
ROUTES = {
    ('POST', '/api/auth/login'), ('POST', '/api/recommendations'), ('POST', '/api/recommendations/refine'), ('POST', VOICE_TRANSCRIBE_PATH), ('POST', VOICE_SPEECH_PATH),
    ('GET', '/api/members'), ('POST', '/api/meal-sessions'),
    ('POST', '/api/cooking-sessions'),
    ('GET', '/api/data/inventory'), ('GET', '/api/data/inventory/recipes'), ('POST', '/api/data/inventory/events'),
    ('POST', '/api/inventory/normalize'),
    ('POST', '/api/inventory/usage-preview'),
    ('GET', '/api/meal-records'), ('GET', '/api/reports/nutrition'),
    ('GET', '/api/data-releases'), ('GET', '/api/data-quality/summary'), ('GET', '/api/data/status'),
    ('GET', '/api/nutrition'), ('GET', '/api/ingredients/search'),
    ('GET', '/api/data/catalog/recipes'),
    ('GET', '/api/auth/session'), ('POST', '/api/auth/logout'),
    ('POST', '/api/auth/register'), ('POST', '/api/auth/account-login'),
    ('GET', '/api/households'), ('POST', '/api/households'),
    ('POST', '/api/chat'),
    ('POST', '/api/meal-plans/adjustments'), ('POST', '/api/meal-plans/substitutions'),
    ('POST', '/api/meal-plans/substitutions/preview'),
    ('POST', '/api/inventory/questions'),
    ('GET', '/api/reports/nutrition/needs'),
    ('GET', '/api/purchase-suggestions'),
}
RESOURCE_ROUTES = (
    ('PUT', r'/api/data/inventory/items/[1-9][0-9]*/capacity'),
    ('GET', r'/api/recipes/[1-9][0-9]*/instructions'),
    ('GET', r'/api/data/catalog/(?:foods|recipes)/[A-Za-z0-9_.-]{1,128}'),
    ('GET', r'/api/meal-records/[1-9][0-9]*/feedback'),
    ('POST', r'/api/meal-records/[1-9][0-9]*/feedback'),
    ('GET', r'/api/households/[1-9][0-9]*'),
    ('GET', r'/api/households/[1-9][0-9]*/members'),
    ('POST', r'/api/households/[1-9][0-9]*/members'),
    ('PATCH', r'/api/households/[1-9][0-9]*/members/[1-9][0-9]*'),
    ('GET', r'/api/meal-records/[1-9][0-9]*'),
    ('POST', r'/api/data/inventory/events/[1-9][0-9]*/confirm'),
    ('POST', r'/api/data/inventory/events/[1-9][0-9]*/reject'),
    ('GET', r'/api/recommendations/[1-9][0-9]*'),
    ('GET', r'/api/cooking-sessions/[1-9][0-9]*'),
    ('POST', r'/api/cooking-sessions/[1-9][0-9]*/ingredients'),
    ('POST', r'/api/cooking-sessions/[1-9][0-9]*/complete'),
    ('POST', r'/api/cooking-sessions/[1-9][0-9]*/questions'),
    ('POST', r'/api/cooking-sessions/[1-9][0-9]*/substitutions'),
    ('POST', r'/api/cooking-sessions/[1-9][0-9]*/substitutions/(?:apply|evidence)'),
    ('POST', r'/api/cooking-sessions/[1-9][0-9]*/dialogue'),
)
FEEDBACK_ROUTES = (
    ('GET', r'/api/meal-records/[1-9][0-9]*/participants/[1-9][0-9]*/feedback'),
    ('PUT', r'/api/meal-records/[1-9][0-9]*/participants/[1-9][0-9]*/feedback'),
)


def feedback_enabled():
    value = os.getenv('KINI_B_MEAL_FEEDBACK_ENABLED', '0')
    if value not in {'0', '1'}:
        raise RuntimeError('Explicit feedback feature flag must be 0 or 1')
    return value == '1'


def demo_account_login_enabled():
    return (os.getenv('KINI_B_STORAGE') == 'synthetic-sqlite'
            and os.getenv('KINI_B_DEMO_ACCOUNT_LOGIN') == '1')


def failure(code):
    message = {
        'deadline_exceeded': '추천 처리 시간이 초과됐습니다. 선택한 가족과 조건은 유지됩니다. 다시 요청해 주세요.',
        'busy': '다른 AI 요청을 처리하고 있습니다. 잠시 후 다시 요청해 주세요.',
        'recipe_catalog_unavailable': '승인된 활성 레시피 데이터를 확인해 주세요.',
    }.get(code, 'AI 연결 오류로 추천을 만들지 못했습니다. 잠시 후 다시 시도해 주세요.')
    return {'status': 'api_error', 'ai_error_code': code, 'recommendations': [],
            'excluded': [], 'excluded_candidates': [],
            'message': message}



def operation_failure(value, path):
    """Describe dispatcher failures in the feature the user actually requested."""
    if not isinstance(value, dict) or value.get('status') != 'api_error':
        return value
    if path.startswith('/api/recommendation') or path.startswith('/api/meal-plans'):
        return value
    feature = next((label for prefix, label in (
        ('/api/meal-reminders', '식사 알림'), ('/api/cooking-sessions', '조리'),
        ('/api/reports', '영양 보고서'), ('/api/meal-records', '식사 기록'),
        ('/api/fridges', '냉장고 사진'), ('/api/data/inventory', '식재료'),
        ('/api/auth', '로그인'),
    ) if path.startswith(prefix)), '요청')
    message = (f'{feature} 처리 시간이 초과됐습니다. 잠시 후 다시 시도해 주세요.'
               if value.get('ai_error_code') == 'deadline_exceeded' else
               f'{feature} 처리를 완료하지 못했습니다. 잠시 후 다시 시도해 주세요.')
    return {**value, 'message': message, 'error': message}


def settings():
    from app.services.ollama_options import shared_weights_enabled
    shared_weights_enabled()  # Reject an invalid opt-in before serving requests.
    if os.getenv('KINI_RECOMMENDATION_PIPELINE', 'legacy') not in {'legacy', 'langchain'}:
        raise RuntimeError('Unknown recommendation pipeline')
    feedback_enabled()
    mode = os.environ.get('KINI_B_AI_MODE')
    if os.getenv('KINI_RECOMMENDATION_PIPELINE', 'legacy') == 'langchain' and mode != 'real':
        raise RuntimeError('LangChain ranking requires the real AI mode')
    storage = os.environ.get('KINI_B_STORAGE')
    if mode not in MODES or storage not in {'synthetic-sqlite', 'postgres'}:
        raise RuntimeError('Explicit B AI and storage modes are required')
    fault = os.getenv('KINI_B_SYNTHETIC_EXTERNAL_FAULT', '')
    if fault and (mode in {'real', 'rules-only'} or fault not in {'error', 'timeout'}):
        raise RuntimeError('Fault injection is synthetic-only')
    if storage == 'synthetic-sqlite':
        path = Path(os.environ['KINI_DB_PATH'])
        if not path.is_absolute() or not path.is_file():
            raise RuntimeError('Prepare an isolated synthetic DB first')
        with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as db:
            marker = db.execute("SELECT value FROM metadata WHERE key='b_store_purpose'").fetchone()
            if marker != ('synthetic-only',):
                raise RuntimeError('Synthetic store marker is required')
        if os.getenv('KINI_DB_BACKEND', 'sqlite') != 'sqlite':
            raise RuntimeError('Storage configuration mismatch')
        if mode == 'real' and os.getenv('KINI_B_EXTERNAL_APPROVED') != '1':
            raise RuntimeError('External account/project/balance review is required')
    else:
        if os.getenv('KINI_DB_BACKEND') != 'postgres' or os.getenv('KINI_SEED_DEMO') != '0':
            raise RuntimeError('Postgres requires explicit backend and seed disabled')
        if mode not in {'real', 'rules-only'}:
            raise RuntimeError('Synthetic AI modes require isolated synthetic storage')
    if mode not in {'synthetic-fake', 'rules-only'} and not os.getenv('OLLAMA_MODEL'):
        raise RuntimeError('Required Ollama model is missing')
    if mode == 'real' and (os.getenv('KINI_B_EXTERNAL_APPROVED') != '1' or
                           not os.getenv('OPENAI_API_KEY') or not os.getenv('OPENAI_RECOMMENDATION_MODEL')):
        raise RuntimeError('Approved external project configuration is required')
    if mode == 'real' and not all(os.getenv(key) for key in ('KINI_OPENAI_BUDGET_FILE', 'KINI_OPENAI_TEST_MAX_CALLS', 'KINI_OPENAI_TEST_MAX_USD')):
        raise RuntimeError('Explicit persistent OpenAI verification budget is required')
    budget = float(os.getenv('KINI_B_DEADLINE_SECONDS', '15'))
    if not 1 <= budget <= 90:
        raise RuntimeError('Deadline must be between 1 and 90 seconds')
    if any(os.getenv(key, '').lower() in {'1', 'true'} for key in
           ('LANGCHAIN_TRACING', 'LANGCHAIN_TRACING_V2', 'LANGSMITH_TRACING')):
        raise RuntimeError('External tracing must be disabled')
    return mode, storage, budget


def prime_inspector_at_startup():
    """Run before Gunicorn accepts work; no profiles or external model calls."""
    mode, _, _ = settings()
    if mode == 'real' and os.getenv('KINI_RECOMMENDATION_PIPELINE','legacy') == 'langchain':
        # Warm the exact synthetic frame used by Ready. Subsequent probes still
        # require a fresh decision, but can reuse the model's public prefix.
        try:
            inspect_readiness()
        except Exception:
            raise RuntimeError('recommendation_inspector_startup_failed') from None


def warm_speech_at_startup():
    """Load installed local weights before serving, never a sample/user recording."""
    if os.getenv('KINI_PERSISTENT_SPEECH') != '1': return False
    from app.services.local_speech_worker import worker
    try:
        return worker.call('warm',None,timeout=15) is True
    except Exception:
        # Speech remains retryable; an optional model must not stop the API.
        return False


def inspect_readiness(*, timeout=INSPECTOR_SETUP_SECONDS):
    from app.services.ai.runtime_inspector import OllamaPrivacyInspector
    if os.getenv('KINI_RECOMMENDATION_PIPELINE', 'legacy') == 'langchain':
        # Inspect one synthetic frame using the production encoder. Its public
        # policy/schema prefix is also the one the next ranking request needs.
        from app.services.ai.private_ranking import prepare_payload
        prepare_payload(
            {'meal_type': 'dinner', 'cook_time_limit_minutes': 20, 'purchase_allowed': False},
            {'recommendations': [{
                'cook_time_minutes': 20, 'stock_status': 'complete',
                'nutrition_per_serving': {'energy_kcal': 500, 'protein_g': 20,
                                          'carbohydrate_g': 60, 'fat_g': 20, 'sodium_mg': 300},
                'ranking_facts': {'disliked_matches': 0, 'recent_meals_7d': 0},
            }]},
            OllamaPrivacyInspector(timeout=timeout),
        )
        return
    # Probe the real wire contract. An arbitrary health-labelled
    # object is not a valid AI request and can be rightly rejected.
    probe = {'schema_version': 'ai-recommendation-v1', 'participant_count': 1,
             'meal_type': 'dinner', 'cook_time_limit_minutes': 20,
             'purchase_allowed': False, 'constraint_codes': [],
             'validated_candidates': [{'candidate_code': 'candidate_1',
                 'cook_time_minutes': 20, 'nutrition_per_serving': {'energy_kcal': 500},
                 'recommendation_reason_codes': []}], 'excluded_reason_codes': []}
    from app.services.ai.wire_schema import OutboundRecommendation
    OutboundRecommendation.model_validate(probe)
    inspector=OllamaPrivacyInspector(timeout=10)
    if inspector.inspect(probe) is not True:
        raise RuntimeError('inspector not ready')


def warm_recommendation_dialogue_at_startup():
    if os.getenv('KINI_RECOMMENDATION_DIALOGUE_PROVIDER','local')=='openai':
        from app.services.recommendation_dialogue_worker import worker
        worker.call(timeout=25)


def warm_cooking_explanation_at_startup():
    if os.getenv('KINI_COOKING_EXPLANATION_WARMUP') != '1':
        return False
    from app.services.cooking_dialogue_ai import warm_explanation_model
    return warm_explanation_model()


def warm_reads_at_startup():
    if os.getenv('KINI_PERSISTENT_READS') != '1': return False
    from app.services.read_request_worker import pool
    try:
        pool.warm(timeout=12)
        return True
    except Exception:
        pool.close()
        return False


def internal_app(mode, *, authorize_speech=False):
    # Imports are lazy; no audio/video models are loaded for this text service.
    from app.services import recommendation_api as api
    from app.services.local_auth_api import api as auth
    from app.services.family_api import api as families
    from app.services.meal_reporting_api import api as reports
    from app.services.data_status_api import api as data_status
    from app.services.local_identity import authorize, AuthenticationError, AuthorizationError
    from app.services.recommendation_repository import open_db
    from app.services.ai.privacy_gateway import PrivacyGateway
    from app.services.ai.openai_client import FakeOpenAIRecommendationClient, HttpOpenAIRecommendationClient, OpenAIClientError, OpenAITimeoutError
    from app.services.ai.runtime_inspector import OllamaPrivacyInspector, SyntheticPrivacyInspector
    inspector = None if mode == 'rules-only' else SyntheticPrivacyInspector() if mode == 'synthetic-fake' else OllamaPrivacyInspector(timeout=10)
    external = None if mode == 'rules-only' else HttpOpenAIRecommendationClient(timeout_seconds=5) if mode == 'real' else FakeOpenAIRecommendationClient()
    fault = os.getenv('KINI_B_SYNTHETIC_EXTERNAL_FAULT', '')
    if fault:
        if mode == 'real' or fault not in {'error', 'timeout'}:
            raise RuntimeError('Fault injection is synthetic-only')
        class FailedSyntheticExternal:
            def explain(self, payload):
                if fault == 'timeout':
                    time.sleep(5)
                    raise OpenAITimeoutError('synthetic timeout')
                raise OpenAIClientError('synthetic failure')
        external = FailedSyntheticExternal()
    app = Flask('kini_b_internal')
    app.config['B_RULES_ONLY'] = mode == 'rules-only'
    app.config['B_AI_MODE'] = mode
    app.config['B_PRIVACY_GATEWAY'] = PrivacyGateway(inspector, required=True)
    app.config['B_AI_CLIENT'] = external
    app.config['MAX_CONTENT_LENGTH'] = VOICE_MAX_BYTES
    app.config['LOCAL_AUTH_AUTO_HOUSEHOLD'] = demo_account_login_enabled()
    if authorize_speech:
        app.config['B_STT_TRANSCRIBER'] = lambda data: '__authorized__'
        app.config['B_TTS_SYNTHESIZER'] = lambda text: b'authorized'
    from app.services.lg_kini_repository import enabled as lg_kini_enabled
    if lg_kini_enabled():
        from app.services.lg_kini_api import api as lg_api, signer
        signer()  # Fail startup rather than silently use an unsigned session.
        app.register_blueprint(lg_api)
        @app.errorhandler(Exception)
        def lg_failure(error):
            from werkzeug.exceptions import HTTPException
            if isinstance(error,HTTPException):
                return jsonify(error='요청 경로와 형식을 확인해 주세요.'),error.code
            return jsonify(error='DB 또는 AI 요청을 완료하지 못했습니다. 기존 내용은 유지됩니다.'),503
        return app

    @app.before_request
    def identity_boundary():
        if request.path != VOICE_TRANSCRIBE_PATH and len(request.get_data(cache=True)) > 16384:
            return jsonify(error='요청 데이터가 너무 큽니다.'),413
        # These handlers enforce their own cookie/account-token scope. An account
        # token must never be interpreted as a household inventory session.
        if request.path in {'/api/auth/login', '/api/auth/session', '/api/auth/logout',
                            '/api/auth/register', '/api/auth/account-login', '/api/households'}:
            return None
        scheme, _, token = request.headers.get('Authorization', '').partition(' ')
        if scheme.lower() != 'bearer' or not token.strip():
            return jsonify({'error': '인증이 필요합니다.'}), 401
        body = request.get_json(silent=True) or {}
        if not isinstance(body, dict):
            return jsonify({'error': '요청 형식을 확인해 주세요.'}), 400
        try:
            with closing(open_db()) as db:
                household = body.get('household_id', request.args.get('household_id', type=int))
                if request.path == '/api/members' and type(household) is not int:
                    return jsonify({'error': '가구를 지정해 주세요.'}), 400
                read_question = request.path in {VOICE_TRANSCRIBE_PATH, VOICE_SPEECH_PATH, '/api/recommendations/refine', '/api/chat', '/api/inventory/questions', '/api/inventory/usage-preview', '/api/meal-plans/adjustments', '/api/meal-plans/substitutions', '/api/meal-plans/substitutions/preview'} or bool(re.fullmatch(r'/api/cooking-sessions/[1-9][0-9]*/(?:questions|dialogue|substitutions(?:/evidence)?)', request.path))
                identity = authorize(db, token.strip(), household_id=household, write=request.method != 'GET' and not read_question)
                match = re.fullmatch(r'/api/(recommendations|cooking-sessions)/([1-9][0-9]*)(?:/ingredients|/complete|/questions|/dialogue|/substitutions(?:/apply|/evidence)?)?', request.path)
                resources = []
                if request.path in {'/api/meal-plans/adjustments','/api/meal-plans/substitutions','/api/meal-plans/substitutions/preview'} and body.get('cooking_session_id') is not None:
                    resources.append(('cooking_sessions', body['cooking_session_id']))
                if match:
                    resources.append(('recommendation_requests' if match[1] == 'recommendations' else 'cooking_sessions', int(match[2])))
                if request.path == '/api/cooking-sessions':
                    resources.extend([('meal_sessions', body.get('meal_session_id')),
                                      ('recommendation_requests', body.get('recommendation_request_id'))])
                for table, resource_id in resources:
                    row = db.execute(f'SELECT household_id FROM {table} WHERE id=?', (resource_id,)).fetchone()
                    if not row or row['household_id'] != identity['household_id']:
                        return jsonify({'error': '접근할 수 없습니다.'}), 403
                if request.path == '/api/recommendations' and request.method == 'POST':
                    # Reject unknown/raw input rather than letting Pydantic silently
                    # remove it before the privacy gateway sees the source.
                    from app.services.recommendation_models import RecommendationRequest
                    from app.services.ai.privacy_gateway import _unsafe_source_field
                    if _unsafe_source_field(body) or set(body) - set(RecommendationRequest.model_fields):
                        return jsonify({'status': 'privacy_blocked', 'recommendations': [],
                                        'excluded': [], 'excluded_candidates': []}), 201
        except AuthenticationError:
            return jsonify({'error': '인증이 필요합니다.'}), 401
        except AuthorizationError:
            return jsonify({'error': '접근 권한이 없습니다.'}), 403
    app.register_blueprint(auth)
    app.register_blueprint(families)
    app.register_blueprint(reports)
    # Preserve the existing A-confirmed-outflow completion contract. The outer
    # dispatcher still excludes all A inventory mutation endpoints.
    app.register_blueprint(data_status)
    app.register_blueprint(api.api)
    from app.services.cooking_dialogue_api import api as cooking_dialogue
    app.register_blueprint(cooking_dialogue)
    if feedback_enabled():
        from app.meal_feedback_app import load_feedback_options
        from app.services.meal_feedback import MealFeedbackService
        from app.services.meal_feedback_api import create_meal_feedback_blueprint
        from app.services.meal_feedback_store import SqlFeedbackStore
        options_path = os.getenv('KINI_MEAL_FEEDBACK_OPTIONS_FILE')
        options = load_feedback_options(options_path) if options_path else None
        feedback = MealFeedbackService(SqlFeedbackStore().transaction, options=options)
        app.register_blueprint(create_meal_feedback_blueprint(feedback))
    return app


def database_ready(storage):
    from app.services.lg_kini_repository import enabled, recipe_source
    from app.services.recommendation_repository import connect
    if storage == 'synthetic-sqlite':
        db = sqlite3.connect(Path(os.environ['KINI_DB_PATH']).as_uri() + '?mode=ro', uri=True)
    else:
        db = connect()
    with closing(db):
        lg_enabled = enabled()
        if feedback_enabled() and not lg_enabled:
            options_path = os.getenv('KINI_MEAL_FEEDBACK_OPTIONS_FILE')
            if options_path:
                from app.meal_feedback_app import load_feedback_options
                load_feedback_options(options_path)
            db.execute('SELECT record_id,member_id,status,taste,seasoning,difficulty,revision,updated_at FROM meal_feedback LIMIT 0')
            if storage == 'postgres':
                allowed = all(db.execute("SELECT has_table_privilege(current_user,'meal_feedback',?)", (privilege,)).fetchone()[0]
                              for privilege in ('SELECT', 'INSERT', 'UPDATE'))
                if not allowed:
                    raise RuntimeError('Feedback runtime grants missing')
        tables=('kini_private.accounts','kini_private.members','kini_private.recommendations','kini_private.cooking_sessions','public.recipes') if lg_enabled else (
            'local_accounts','auth_sessions','account_households','members','recipes','recommendation_requests','cooking_sessions')
        for table in tables:
            db.execute(f'SELECT 1 FROM {table} LIMIT 1').fetchone()
        if lg_enabled and recipe_source() == '10000recipe':
            source = '10000recipe'
            from app.services.lg_kini_catalog import LGPublicCatalog
            release = LGPublicCatalog().pointer(db, source)
            return bool(release and db.execute(
                'SELECT 1 FROM public.recipes WHERE release_id=? LIMIT 1',
                (release['release_id'],),
            ).fetchone())
    return True


def dependencies_ready(mode, storage):
    if mode in {'synthetic-fake', 'rules-only'}:
        return database_ready(storage)
    # These probes share no data. Keep the DB connection on its creating
    # thread and both checks inside the same bounded worker and admission gate.
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=1) as executor:
        inspection = executor.submit(inspect_readiness)
        available = database_ready(storage)
        inspection.result()
        return available


def _serve_http(app, args):
    method, path, query, body, authorization, cookie, secure = args[:7]
    response = app.test_client(use_cookies=False).open(path + ('?' + query if query else ''),
        method=method, data=body, content_type=args[7] if len(args)>7 else 'application/json',
        base_url='https://localhost' if secure else 'http://localhost',
        headers={'Authorization': authorization, 'Cookie': cookie})
    return (response.get_json(silent=True) or failure('invalid_response'), response.status_code,
            response.headers.getlist('Set-Cookie'))


def _recommendation_request(args):
    """Only an actual ranking request may consume the prepared worker."""
    method, path, _, body = args[:4]
    if method != 'POST':
        return False
    if path == '/api/recommendations':
        return True
    if not re.fullmatch(r'/api/recommendation-conversations/[^/]+/turns', path):
        return False
    try:
        data = json.loads(body)
    except (ValueError, TypeError, RecursionError):
        return False
    return isinstance(data, dict) and data.get('action') == 'confirm'


def _prepare_ranking(mode):
    # Imports only. No model, API client, prompt, key or privacy decision is prepared.
    if mode == 'real' and os.getenv('KINI_RECOMMENDATION_PIPELINE') == 'langchain':
        from app.services.ai.langchain_ranker import assert_no_external_tracing
        assert_no_external_tracing()
        from langchain_openai import ChatOpenAI
        from langchain_core.prompts import ChatPromptTemplate


def child(pipe, operation, args):
    # Suppress third-party/Flask traceback, body, token and exception logging.
    logging.disable(logging.CRITICAL)
    try:
        mode, storage, _ = settings()
        if operation == 'ready':
            if not dependencies_ready(mode, storage):
                pipe.send((failure('recipe_catalog_unavailable'), 503))
                return
            pipe.send(({'status': 'ready', 'storage': storage, 'ai_mode': mode,
                        'required_inspector': 'disabled' if mode == 'rules-only' else 'fake' if mode == 'synthetic-fake' else 'ollama',
                        'external_ai': 'disabled' if mode == 'rules-only' else 'openai' if mode == 'real' else 'fake',
                        'synthetic_external_fault': os.getenv('KINI_B_SYNTHETIC_EXTERNAL_FAULT') or None}, 200))
        else:
            app=internal_app(mode, authorize_speech=operation == 'speech_authorize')
            app.config['B_RECOMMENDATION_PROGRESS'] = lambda stage: pipe.send(('recommendation_stage', stage))
            if operation == 'prepare':
                from app.services.recommendation_preparation import LIFETIME
                from app.services.recipe_search_snapshot import prepare_public
                expires = time.monotonic() + LIFETIME
                if args[:2] != ('POST', '/api/recommendations/prepare') or storage != 'postgres':
                    raise ValueError()
                app.config['B_PREPARING_RECOMMENDATION'] = True
                prepared = _serve_http(app, args)
                app.config.pop('B_PREPARING_RECOMMENDATION')
                args = None
                if prepared[1] != 200 or prepared[0].get('prepared') is not True:
                    pipe.send(prepared)
                    return
                prepare_public()
                _prepare_ranking(mode)
                pipe.send(prepared)
                # No transaction, DB connection or client stays open while waiting.
                if not pipe.poll(max(0, expires - time.monotonic())):
                    return
                args = pipe.recv()
                if not _recommendation_request(args):
                    raise ValueError()
            pipe.send(_serve_http(app, args))
    except Exception:
        pipe.send((failure('dependency_unavailable'), 503))
    finally:
        pipe.close()


def _stop_child(process, receiver):
    receiver.close()
    if process.pid:
        if process.is_alive():
            process.terminate()
        process.join(timeout=.2)
        if process.is_alive():
            process.kill()
            process.join(timeout=.2)


class _NextRecommendation:
    """At most one speculative worker. Never queue a real request behind preparation."""
    def __init__(self):
        self.lock = threading.Lock()
        self.pending = None

    def take(self, authorization):
        if not self.lock.acquire(False):
            return None
        try:
            if not self.pending:
                return None
            key, expires, process, receiver = self.pending
            if time.monotonic() >= expires or not process.is_alive():
                self.pending = None
                _stop_child(process, receiver)
            elif key == sha256(authorization.encode()).digest():
                self.pending = None
                return process, receiver
        finally:
            self.lock.release()

    def prepare(self, args, budget):
        if args[4][:7].lower() != 'bearer ':
            return {'error': '다시 로그인해 주세요.'}, 401
        if not self.lock.acquire(False):
            return {'prepared': False}, 200
        try:
            if self.pending:
                key, expires, process, receiver = self.pending
                if (time.monotonic() < expires and process.is_alive()
                        and key != sha256(args[4].encode()).digest()):
                    return {'prepared': False}, 200
                _stop_child(process, receiver)
                self.pending = None
            return bounded('prepare', args, min(10, budget), slot=self)
        finally:
            self.lock.release()


def bounded(operation, args, budget, *, slot=None):
    started = time.monotonic()
    warm = slot.take(args[4]) if slot and operation == 'http' else None
    if warm:
        process, receiver = warm
    else:
        context = mp.get_context('spawn')
        receiver, sender = context.Pipe(duplex=operation == 'prepare')
        process = context.Process(target=child, args=(sender, operation, args), daemon=True)
    stage = None
    keep = False
    timings = []
    previous = started
    try:
        if warm:
            receiver.send(args)
        else:
            process.start()
            sender.close()
        while receiver.poll(max(0, budget - (time.monotonic() - started))):
            try:
                result = receiver.recv()
            except EOFError:
                return failure('worker_failed'), 503
            if isinstance(result, tuple) and len(result) == 2 and result[0] == 'recommendation_stage':
                from app.services.recommendation_progress import STAGES
                if isinstance(result[1], str) and result[1] in STAGES:
                    now = time.monotonic()
                    timings.append(f"{stage or 'startup'};dur={(now - previous)*1000:.1f}")
                    stage, previous = result[1], now
                # Progress never extends the original wall deadline.
                if time.monotonic() - started >= budget: break
                continue
            if operation == 'prepare' and result[1] == 200 and result[0].get('prepared') is True:
                from app.services.recommendation_preparation import LIFETIME
                slot.pending = (sha256(args[4].encode()).digest(), started + LIFETIME, process, receiver)
                keep = True
            if stage and args and len(result) == 3 and _recommendation_request(args):
                timings.append(f'{stage};dur={(time.monotonic()-previous)*1000:.1f}')
                return (*result, ', '.join(timings))
            return result
        result = failure('deadline_exceeded')
        if stage is not None:
            from app.services.recommendation_progress import STAGES
            result['processing_stage'] = stage
            result['message'] += ' 지연 단계: ' + STAGES[stage] + '.'
        return result, 504
    except (OSError, EOFError):
        return failure('worker_failed'), 503
    finally:
        if not keep:
            _stop_child(process, receiver)
        if not warm:
            sender.close()


def create_app():
    mode, storage, budget = settings()
    if storage == 'postgres':
        from scripts.ops.check_server_db import check
        check()  # A's read-only TLS/schema/migration/restricted-role gate.
        if os.getenv('KINI_WARM_PUBLIC_RECIPES') == '1':
            from app.services import recipe_search_snapshot, lg_kini_repository
            if lg_kini_repository.enabled() and lg_kini_repository.recipe_source() == '10000recipe':
                recipe_search_snapshot.start()
    app = Flask('kini_b_runtime', root_path=str(Path(__file__).resolve().parent))
    from app.services.static_delivery import configure
    deliver_static = configure(app)
    app.register_blueprint(ingredient_images)
    app.register_blueprint(thinq_demo)
    app.config['MAX_CONTENT_LENGTH'] = VOICE_MAX_BYTES
    gate = threading.BoundedSemaphore(1)
    next_recommendation = (_NextRecommendation() if storage == 'postgres'
        and os.getenv('KINI_PREPARE_RECOMMENDATIONS', '1') == '1'
        and os.getenv('KINI_WARM_PUBLIC_RECIPES') == '1'
        and os.getenv('KINI_PERSISTENT_READS') == '1' else None)
    from app.services import gpu_stt
    gpu_endpoint = gpu_stt.configured_endpoint()
    gpu_gate = threading.BoundedSemaphore(gpu_stt.SLOTS)

    @app.get('/')
    @app.get('/mobile')
    @app.get('/fridge')
    def screen():
        page = render_template('index.html', device_mode=request.path[1:] or 'auto')
        if budget > 60:
            page=page.replace('<head>',f'<head><script>window.KINI_RECOMMENDATION_WAIT_MS={int((budget+10)*1000)};</script>',1)
        from app.services.lg_kini_repository import enabled
        if enabled():
            page=page.replace('<head>','<head><script>window.KINI_DB_CONTRACT="lg_kini_v2";</script>',1)
            if next_recommendation:
                page=page.replace('<head>','<head><script>window.KINI_PREPARE_RECOMMENDATIONS=true;</script>',1)
            if os.getenv('KINI_DEMO_ALLOW_UNVERIFIED_COMPOSITION') == '1':
                page=page.replace('<head>','<head><script>window.KINI_DEMO_ALLOW_UNVERIFIED_COMPOSITION=true;</script>',1)
            if os.getenv('KINI_RECOMMENDATION_DIALOGUE_PROVIDER','local')=='openai':
                page=page.replace('<head>','<head><script>window.KINI_EXTERNAL_DIALOGUE=true;</script>',1)
            from app.services.recommendation_conversations import enabled as voice_storage_enabled
            if voice_storage_enabled():
                page=page.replace('<head>','<head><script>window.KINI_VOICE_TEXT_STORAGE=true;</script>',1)
        elif demo_account_login_enabled():
            page = page.replace('<head>', '<head><script>window.KINI_DEMO_ACCOUNT_LOGIN=true;</script>', 1)
        return page

    @app.get('/health/live')
    def live():
        return jsonify({'status': 'alive', 'ai_mode': mode, 'storage': storage})

    @app.get('/health/ready')
    def ready():
        if not gate.acquire(blocking=False):
            return jsonify(failure('busy')), 503
        try:
            body, status = bounded('ready', None, READY_TIMEOUT_SECONDS)
            return jsonify(body), status
        finally:
            gate.release()

    @app.route('/api/<path:rest>', methods=['GET', 'POST', 'PUT', 'PATCH', 'DELETE'])
    def dispatch(rest):
        from app.services.lg_kini_repository import enabled
        from app.services.lg_kini_api import permitted_route
        revised = enabled()
        if revised and not permitted_route(request.method,request.path):
            return jsonify(error='새 DB 계약에서 제공하지 않는 경로입니다.'),404
        if not revised and (request.method, request.path) not in ROUTES and not any(
                method == request.method and re.fullmatch(pattern, request.path)
                for method, pattern in RESOURCE_ROUTES + (FEEDBACK_ROUTES if feedback_enabled() else ())):
            return jsonify({'error': '이 B 텍스트 배포에서 제공하지 않는 경로입니다.'}), 404
        body = request.get_data()
        external_analysis = revised and request.path in {
            '/api/external-meals/analyze', '/api/external-meals/identify', '/api/external-meals/catalog/identify',
        }
        reminder_audio=request.path=='/api/meal-reminders/voice/transcribe'
        if request.path != VOICE_TRANSCRIBE_PATH and len(body)>(VOICE_MAX_BYTES if external_analysis or reminder_audio else 16384):
            return jsonify(error='요청 데이터가 너무 큽니다.'),413
        try:
            query = request.query_string.decode('utf-8')
        except UnicodeDecodeError:
            return jsonify({'error': '조회 조건의 문자 인코딩을 확인해 주세요.'}), 400
        # Model-bearing dialogue shares inference capacity with recommendations.
        # Explicit local controls remain available while inference is busy.
        needs_gate = request.method == 'POST' and (request.path in {
            '/api/meal-reminders/voice/claim','/api/meal-reminders/voice/transcribe',
            '/api/reports/period/weekly','/api/reports/period/monthly',
            VOICE_TRANSCRIBE_PATH, VOICE_SPEECH_PATH, '/api/recommendations','/api/recommendations/refine','/api/meal-plans/adjustments','/api/meal-plans/substitutions',
            '/api/external-meals/analyze','/api/external-meals/identify',
            '/api/external-meals/catalog/identify','/api/external-meals/catalog/nutrition'} or
            bool(re.fullmatch(r'/api/cooking-sessions/[1-9][0-9]*/substitutions(?:/evidence)?',request.path)))
        recommendation_execution = request.method == 'POST' and request.path == '/api/recommendations'
        preparation_execution = revised and request.method == 'POST' and bool(re.fullmatch(r'/api/recommendations/[^/]+/preparation',request.path))
        if revised and request.method=='POST' and re.fullmatch(r'/api/recommendation-conversations/[^/]+/turns',request.path):
            data=request.get_json(silent=True)
            needs_gate=not isinstance(data,dict) or data.get('action') not in {'cancel','end'}
            recommendation_execution = isinstance(data,dict) and data.get('action') == 'confirm'
        if revised and request.method=='POST' and re.fullmatch(r'/api/recommendations/[^/]+/pre-cooking-substitutions',request.path):
            data=request.get_json(silent=True)
            needs_gate=not isinstance(data,dict) or data.get('stage','cache') in {'suggest','verify','inspect','assess','adapt'}
        if revised and request.method=='POST' and re.fullmatch(r'/api/recommendations/[^/]+/pre-cooking-substitutions/preview',request.path):
            needs_gate=True  # A DB/cache choice may still need an AI recipe draft.
        dialogue_path=(bool(re.fullmatch(r'/api/cooking-sessions/[^/]+/dialogue',request.path)) if revised else
            bool(re.fullmatch(r'/api/cooking-sessions/[1-9][0-9]*/dialogue',request.path)))
        if (os.getenv('KINI_COOKING_LOCAL_AI', '0') == '1' and request.method == 'POST'
                and dialogue_path):
            payload = request.get_json(silent=True)
            if isinstance(payload, dict) and payload.get('action') == 'utterance':
                from app.services.cooking_dialogue import COMMANDS, compact
                controls = {value for values in COMMANDS.values() for value in values}
                controls.update({'네', '응', '맞아', '확인', '그렇게해', '그렇게해줘', '아니', '아니요', '취소', '적용하지마'})
                needs_gate = not isinstance(payload.get('text'), str) or compact(payload['text']) not in controls
        remote_stt = bool(gpu_endpoint and request.method == 'POST' and request.path == VOICE_TRANSCRIBE_PATH)
        inference_gate = gpu_gate if remote_stt else gate
        if needs_gate and not inference_gate.acquire(blocking=False):
            return jsonify(failure('busy')), 503
        try:
            if revised and os.getenv('KINI_PERSISTENT_READS') == '1':
                from app.services.read_request_worker import accepts, pool
                read_args = (request.method, request.path, query, body,
                    request.headers.get('Authorization', ''), request.headers.get('Cookie', ''),
                    request.is_secure or request.headers.get('X-Forwarded-Proto') == 'https',
                    request.content_type or 'application/json')
                if accepts(read_args, allow_login=True):
                    try:
                        result = pool.call(read_args, timeout=budget)
                        response = jsonify(result[0]); response.status_code = result[1]
                        for cookie in result[2]: response.headers.add('Set-Cookie', cookie)
                        return response
                    except TimeoutError: return jsonify(failure('deadline_exceeded')), 504
                    except RuntimeError: return jsonify(failure('dependency_unavailable')), 503
            cloud_dialogue = os.getenv('KINI_RECOMMENDATION_DIALOGUE_PROVIDER','local') == 'openai'
            if (request.method == 'POST' and request.path == '/api/recommendations/refine'
                    and (cloud_dialogue or (revised and next_recommendation))):
                from app.services.recommendation_dialogue_worker import worker
                try:
                    result=worker.call((request.method,request.path,query,body,
                        request.headers.get('Authorization',''),request.headers.get('Cookie',''),
                        request.is_secure or request.headers.get('X-Forwarded-Proto')=='https',
                        request.content_type or 'application/json'),timeout=min(budget,20 if cloud_dialogue else 35))
                    response=jsonify(result[0]);response.status_code=result[1]
                    for cookie in result[2]: response.headers.add('Set-Cookie',cookie)
                    return response
                except TimeoutError: return jsonify(failure('deadline_exceeded')),504
                except RuntimeError: return jsonify(failure('dependency_unavailable')),503
            if remote_stt or (os.getenv('KINI_PERSISTENT_SPEECH')=='1' and request.path in {VOICE_TRANSCRIBE_PATH,VOICE_SPEECH_PATH}):
                import base64
                from app.services.local_speech_worker import worker
                started=time.monotonic()
                args=(request.method,request.path,query,b'authorize' if request.path==VOICE_TRANSCRIBE_PATH else body,
                    request.headers.get('Authorization',''),request.headers.get('Cookie',''),request.is_secure or
                    request.headers.get('X-Forwarded-Proto')=='https',request.content_type or 'application/json')
                try:
                    if revised and os.getenv('KINI_PERSISTENT_READS') == '1':
                        from app.services.read_request_worker import pool
                        checked = pool.call(('speech_authorize', *args[1:]), timeout=min(8, budget))
                    else:
                        checked = bounded('speech_authorize', args, min(8, budget))
                    if checked[1] != 200:
                        return jsonify(checked[0]), checked[1]
                    source = {key: checked[0][key] for key in ('source_request_id', 'scope') if key in checked[0]}
                    remaining=max(0,min(15,budget)-(time.monotonic()-started))
                    if request.path==VOICE_TRANSCRIBE_PATH:
                        if not 0<len(body)<=VOICE_MAX_BYTES: return jsonify(error='음성은 2MB 이하로 보내 주세요.'),413
                        if remote_stt:
                            text = gpu_stt.transcribe(gpu_endpoint, body, request.mimetype, remaining)
                        else:
                            text=worker.call('transcribe',body,timeout=remaining)
                        if not isinstance(text,str) or not 0<len(text.strip())<=1000: raise ValueError()
                        return jsonify(**source,transcript=text.strip())
                    data=request.get_json()
                    wav=worker.call('speak',data['text'],timeout=remaining)
                    return jsonify(**source,audio_base64=base64.b64encode(wav).decode('ascii'),mime_type='audio/wav')
                except TimeoutError: return jsonify(error='음성 처리 시간이 초과됐습니다. 기존 조건은 유지됩니다.'),504
                except Exception: return jsonify(error='음성 처리를 완료하지 못했습니다. 다시 말씀해 주세요.'),503
            args = (request.method, request.path,
                query, body, request.headers.get('Authorization', ''),
                request.headers.get('Cookie', ''), request.is_secure or
                request.headers.get('X-Forwarded-Proto') == 'https', request.content_type or 'application/json')
            if revised and next_recommendation and args[:2] == ('POST', '/api/recommendations/prepare'):
                result = next_recommendation.prepare(args, budget)
            elif revised and next_recommendation and recommendation_execution:
                result = bounded('http', args, budget, slot=next_recommendation)
            else:
                result = bounded('http', args,
                    min(budget,15) if request.path in {VOICE_TRANSCRIBE_PATH,'/api/meal-reminders/voice/claim','/api/meal-reminders/voice/transcribe'} else
                budget if recommendation_execution else min(budget,60) if preparation_execution and budget > 60 else min(budget,35))
            response = jsonify(result[0])
            if len(result) > 3:
                response.headers['Server-Timing'] = result[3]
            response.status_code = result[1]
            for cookie in result[2] if len(result) > 2 else ():
                response.headers.add('Set-Cookie', cookie)
            return response
        finally:
            if needs_gate:
                inference_gate.release()

    @app.after_request
    def no_cache(response):
        if response.status_code >= 500 and response.is_json:
            value = response.get_json(silent=True)
            updated = operation_failure(value, request.path)
            if updated is not value:
                response.set_data(app.json.dumps(updated))
        if request.endpoint != 'ingredient_images.packaged_thumbnail' or response.status_code not in (200, 304):
            response.headers['Cache-Control'] = 'no-store'
        if request.path in {'/api/fridges/latest-photos', '/api/fridges/unknown-objects', '/api/fridges/inventory-photos'}:
            response.headers['Pragma'] = 'no-cache'
        response.headers['X-Content-Type-Options'] = 'nosniff'
        return deliver_static(response)

    @app.errorhandler(413)
    def too_large(_):
        return jsonify({'error': '요청 크기가 제한을 초과했습니다.'}), 413

    return app
