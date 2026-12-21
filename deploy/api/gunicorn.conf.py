bind = '127.0.0.1:5101'
workers = 1
worker_class = 'gthread'
threads = 8
timeout = 40
graceful_timeout = 35
keepalive = 2
preload_app = False
# Never log paths, query strings, headers, bodies, credentials or tracebacks.
accesslog = None
errorlog = '/dev/null'
capture_output = False
limit_request_line = 2048
limit_request_fields = 32
limit_request_field_size = 4096


def post_worker_init(worker):
    # The worker does not serve requests until its constant local policy/schema
    # is ready. Failure aborts boot; this never calls OpenAI or reads profiles.
    from app.b_runtime import (prime_inspector_at_startup, warm_speech_at_startup,
                               warm_recommendation_dialogue_at_startup, warm_reads_at_startup,
                               warm_cooking_explanation_at_startup)
    prime_inspector_at_startup()
    warm_speech_at_startup()
    warm_recommendation_dialogue_at_startup()
    warm_cooking_explanation_at_startup()
    warm_reads_at_startup()
