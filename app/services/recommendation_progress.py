"""Only fixed stage codes cross the disposable worker boundary."""

STAGES = {
    'candidate_loading': '추천 자료 조회',
    'candidate_filtering': '추천 조건 검사',
    'privacy_inspection': '외부 전송 전 개인정보 검사',
    'external_ranking': 'AI 추천 순위 결정',
    'candidate_revalidation': '최신 조건 재확인',
    'saving_recommendation': '추천 결과 저장',
}


def report(stage):
    from flask import current_app, has_app_context
    if stage not in STAGES:
        raise ValueError('Unknown recommendation stage')
    if has_app_context():
        callback = current_app.config.get('B_RECOMMENDATION_PROGRESS')
        if callback is not None:
            callback(stage)
