"""미기록 식사 알림·먹은 음식 기록 로컬 시연 서버 (담당: 조민준).

팀 공용 화면(app/)과 별개인 시연용이다. 127.0.0.1에서만 열고 로그인이 없으므로 시연 외에 쓰지 않는다.
  python -m modules.meal_record.demo_web                       # 로컬 합성 가구(DB 없음)
  python -m modules.meal_record.demo_web --account <계정 UUID>  # Supabase kini_private 조회 전용
영양 분석은 OpenAI: 환경변수 또는 현재 폴더 .env의 OPENAI_API_KEY (모델은 OPENAI_MEAL_ANALYSIS_MODEL, 기본 gpt-5.4-mini).
네트워크 없이 보려면 KINI_MEAL_ANALYZER=demo.
"""
from __future__ import annotations

import argparse
from datetime import date, datetime
from pathlib import Path

from .fridge_activity import DummyFridgeVisionSource, demo_captures
from .meal_analysis import configured_analyzer
from .meal_intake import IntakeError, SqliteMealRecordStore
from .meal_record_service import MealRecordService
from .meal_reminder_kini_private import (CombinedReminderStore, KiniPrivateMealSource, LocalAwareReminderStore,
                                         SqliteReminderStateStore, _connect_from_env, _now)
from .meal_reminders import COOKING_STATES, KST, InMemoryReminderStore, ReminderStoreError

DEMO_HOUSEHOLD = 'local-demo-household'
DEMO_MEMBERS = [
    {'id': 'demo-dad', 'name': '아빠', 'allergy_status': 'none', 'allergies': [],
     'preferences': {'food': [{'kind': 'health_condition', 'value': '당뇨'}]}},
    {'id': 'demo-mom', 'name': '엄마', 'allergy_status': 'none', 'allergies': [],
     'preferences': {'food': [{'kind': 'nutrition_goal', 'value': '탄수화물 섭취 줄이기'}]}},
    {'id': 'demo-son', 'name': '아들', 'allergy_status': 'declared', 'allergies': ['땅콩'], 'preferences': {}},
    {'id': 'demo-grandma', 'name': '할머니', 'allergy_status': 'unknown', 'allergies': [],
     'preferences': {'food': [{'kind': 'health_condition', 'value': '고혈압'}]}},
]


def build_service(account: str | None, state_dir: Path, fridge_file: str | None) -> tuple[MealRecordService, str]:
    """account가 있으면 Supabase kini_private에서 구성원·건강 정보·기록 상태를 **조회만** 한다(쓰기 없음).
    사용자가 최종 확인한 기록은 Supabase 쓰기 허용 전까지 state_dir의 확인 기록 파일에 보관한다.
    Supabase 쓰기 어댑터(KiniPrivateMealRecordStore)는 격리 DB에서만 검증했고 여기서 연결하지 않는다."""
    state_dir.mkdir(parents=True, exist_ok=True)
    analyzer = configured_analyzer()
    today = datetime.now(KST).date()
    meals = SqliteMealRecordStore(state_dir / 'confirmed_meals.sqlite3')
    if account:
        source = KiniPrivateMealSource(_connect_from_env())
        reminders = LocalAwareReminderStore(
            CombinedReminderStore(source, SqliteReminderStateStore(str(state_dir / 'reminder_state.sqlite3'))), meals)
        household, profiles = account, source.member_profiles
    else:
        base = InMemoryReminderStore()
        for row in DEMO_MEMBERS:
            base.add_member(DEMO_HOUSEHOLD, row['id'])
        reminders = LocalAwareReminderStore(base, meals)
        household, profiles = DEMO_HOUSEHOLD, (lambda _h: DEMO_MEMBERS)
    fridge = (DummyFridgeVisionSource.from_file(fridge_file) if fridge_file
              else DummyFridgeVisionSource({household: demo_captures(today)}))
    return MealRecordService(reminders, fridge, meals, analyzer, profiles), household


def create_app(service: MealRecordService, household: str, access_key: str | None = None):
    """access_key가 있으면(같은 와이파이 공개 시) 주소의 ?key= 또는 쿠키가 맞아야만 열린다."""
    import secrets
    from flask import Flask, abort, jsonify, request, send_from_directory

    app = Flask(__name__)
    app.config['MAX_CONTENT_LENGTH'] = 6 * 1024 * 1024
    page_dir = Path(__file__).resolve().parent / 'demo'

    @app.before_request
    def check_key():
        if not access_key:
            return None
        given = request.args.get('key') or request.cookies.get('kini_demo_key') or ''
        if not secrets.compare_digest(given, access_key):
            abort(403)
        return None

    @app.after_request
    def remember_key(response):
        if access_key and request.args.get('key') == access_key:
            response.set_cookie('kini_demo_key', access_key, httponly=True, samesite='Strict')
        response.headers['Cache-Control'] = 'no-store'
        return response

    def now_arg(body=None):
        value = (body or {}).get('now') or request.args.get('now')
        return _now(value or None)

    def body():
        data = request.get_json(silent=True)
        return data if isinstance(data, dict) else {}

    @app.errorhandler(IntakeError)
    def intake_error(exc):
        return jsonify({'error': exc.to_dict()}), 400

    @app.errorhandler(ValueError)
    @app.errorhandler(KeyError)
    @app.errorhandler(TypeError)
    def value_error(exc):
        return jsonify({'error': {'code': 'invalid', 'message': '입력값을 확인해 주세요.', 'field': None}}), 400

    @app.errorhandler(ReminderStoreError)
    def store_error(_exc):
        return jsonify({'error': {'code': 'store_unavailable', 'message': '기록 상태를 읽지 못했어요. 잠시 후 다시 시도해 주세요.',
                                  'field': None}}), 503

    @app.errorhandler(413)
    def too_large(_exc):
        return jsonify({'error': {'code': 'image_too_large', 'message': '사진이 너무 커요(최대 5MB).',
                                  'field': 'food_input'}}), 413

    @app.get('/')
    def page():
        return send_from_directory(page_dir, 'record.html')          # 간편 기록: 입력 → 분석 → 저장

    @app.get('/flow')
    def flow_page():
        return send_from_directory(page_dir, 'meal_record_demo.html')  # 알림 → 기록 흐름(화면설계서 단계별)

    @app.get('/try')
    def try_page():
        return send_from_directory(page_dir, 'try_analysis.html')      # 분석만(저장 없음, 보낸 내용 확인용)

    @app.post('/api/quick/analyze')
    def quick_analyze():
        photo = request.files.get('photo')
        member_ids = [m for m in request.form.get('member_ids', '').split(',') if m]
        return jsonify(service.quick_record(household, member_ids, request.form.get('meal_date'),
                                            request.form.get('meal_slot'), request.form.get('text'),
                                            photo.read() if photo else None))

    @app.post('/api/intake/<draft_id>/discard')
    def intake_discard(draft_id):
        service.discard(draft_id)
        return jsonify({'discarded': True})

    @app.get('/api/records/recent')
    def records_recent():
        return jsonify({'records': service.recent(household, today=now_arg().date())})

    @app.post('/api/try/analyze')
    def try_analyze():
        photo = request.files.get('photo')
        member_ids = [m for m in request.form.get('member_ids', '').split(',') if m]
        return jsonify(service.quick_analyze(household, member_ids, request.form.get('text'),
                                             photo.read() if photo else None))

    @app.get('/api/state')
    def state():
        from .meal_analysis import _setting
        profiles = service.health_profiles(household)
        return jsonify({'household_id': household, 'analyzer': service.analyzer.name,
                        'model': getattr(service.analyzer, 'model', None),
                        'openai_key_configured': bool(_setting('OPENAI_API_KEY')), 'now': now_arg().isoformat(),
                        'members': [{'member_id': p.member_id, 'name': p.name, 'allergy_status': p.allergy_status,
                                     'allergies': list(p.allergies), 'conditions': list(p.conditions),
                                     'goals': list(p.goals), 'cautions': sorted(p.cautions)} for p in profiles]})

    @app.post('/api/evaluate')
    def evaluate():
        data = body()
        cooking = data.get('cooking_state', 'idle')
        if cooking not in COOKING_STATES:
            raise ValueError('cooking_state')
        return jsonify(service.evaluate(household, now=now_arg(data), cooking_state=cooking))

    @app.get('/api/notices')
    def notices():
        return jsonify({'notices': service.active_notices(household, now=now_arg())})

    @app.post('/api/notices/respond')
    def notice_respond():
        data = body()
        return jsonify(service.respond(household, data['member_id'], date.fromisoformat(data['meal_date']),
                                       data['meal_slot'], data['action'], attempt=int(data['attempt']),
                                       now=now_arg(data)))

    @app.post('/api/intake')
    def intake_open():
        data = body()
        context = {'household_id': household, 'meal_date': data.get('meal_date'), 'meal_slot': data.get('meal_slot'),
                   'source': 'direct'}
        return jsonify(service.open_draft(context, data.get('member_ids') or [], data.get('mode')))

    @app.get('/api/intake/<draft_id>')
    def intake_view(draft_id):
        return jsonify(service.view(draft_id))

    @app.post('/api/intake/<draft_id>/mode')
    def intake_mode(draft_id):
        return jsonify(service.set_mode(draft_id, body().get('mode')))

    @app.post('/api/intake/<draft_id>/input')
    def intake_input(draft_id):
        photo = request.files.get('photo')
        return jsonify(service.set_input(draft_id, request.form.get('text'), photo.read() if photo else None))

    @app.post('/api/intake/<draft_id>/analyze')
    def intake_analyze(draft_id):
        return jsonify(service.analyze(draft_id))

    @app.post('/api/intake/<draft_id>/menu')
    def intake_menu(draft_id):
        return jsonify(service.set_menu(draft_id, body().get('name')))

    @app.post('/api/intake/<draft_id>/member')
    def intake_member(draft_id):
        data = body()
        if data.get('not_eaten'):
            return jsonify(service.not_eaten(draft_id, data.get('member_id')))
        if data.get('clear'):
            return jsonify(service.clear(draft_id, data.get('member_id')))
        return jsonify(service.set_member(draft_id, data.get('member_id'), data.get('quantity'),
                                          data.get('quantity_type', 'servings'), data.get('ratio_basis'),
                                          data.get('total_servings')))

    @app.post('/api/intake/<draft_id>/save')
    def intake_save(draft_id):
        data = body()
        return jsonify(service.save(draft_id, confirmed=data.get('confirmed') is True, now=now_arg(data)))

    @app.post('/api/intake/<draft_id>/recheck')
    def intake_recheck(draft_id):
        return jsonify(service.recheck(draft_id))

    @app.post('/api/intake/<draft_id>/retry')
    def intake_retry(draft_id):
        return jsonify(service.retry(draft_id, now=now_arg(body())))

    return app


def main(argv=None):
    parser = argparse.ArgumentParser(prog='meal_record.demo_web', description='미기록 식사 알림·기록 로컬 시연')
    parser.add_argument('--account', help='kini_private 가구 UUID(읽기 전용). 생략하면 로컬 합성 가구')
    parser.add_argument('--fridge-dummy', help='더미 Vision 결과 JSON 파일({"가구 UUID": [비교 결과…]})')
    parser.add_argument('--state-dir', default='.meal_record_demo', help='로컬 저장 폴더(식사 기록·안내 상태)')
    parser.add_argument('--port', type=int, default=5055)
    parser.add_argument('--lan', action='store_true',
                        help='같은 와이파이의 휴대폰에서 접속 허용(접속 키가 있는 주소로만 열림)')
    args = parser.parse_args(argv)
    service, household = build_service(args.account, Path(args.state_dir), args.fridge_dummy)
    from .meal_analysis import _setting
    import secrets
    import socket
    key = secrets.token_urlsafe(12) if args.lan else None
    host = '0.0.0.0' if args.lan else '127.0.0.1'
    print(f'분석기: {service.analyzer.name} (모델 {getattr(service.analyzer, "model", "-")}), 가구: {household}')
    suffix = f'?key={key}' if key else ''
    print(f'  먹은 음식 기록(입력→분석→저장): http://127.0.0.1:{args.port}/{suffix}')
    print(f'  알림→기록 흐름(단계별):         http://127.0.0.1:{args.port}/flow{suffix}')
    print(f'  분석만(저장 없음):              http://127.0.0.1:{args.port}/try{suffix}')
    if key:
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
                probe.connect(('8.8.8.8', 80))
                lan_ip = probe.getsockname()[0]
        except OSError:
            lan_ip = '<이 PC의 IP>'
        print(f'  휴대폰(같은 와이파이): http://{lan_ip}:{args.port}/?key={key}')
        print('  주의: 이 주소를 아는 사람은 구성원 건강 정보를 볼 수 있어요. 시험이 끝나면 서버를 끄세요(Ctrl+C).')
    if service.analyzer.name == 'openai' and not _setting('OPENAI_API_KEY'):
        print('OPENAI_API_KEY가 없어 분석이 "AI 분석 설정 없음"으로 나와요. 실행 폴더 .env에 키를 넣고 다시 켜 주세요.')
    create_app(service, household, key).run(host=host, port=args.port, debug=False)


if __name__ == '__main__':
    main()
