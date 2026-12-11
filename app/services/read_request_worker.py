"""Bounded read/login processes. Never cache credentials or private responses."""
import atexit
import logging
import multiprocessing as mp
import os
import queue
import re
import time

from .lg_kini_ids import ENTITY_ID_PATTERN


PATHS = frozenset({
    '/api/auth/session', '/api/data-releases', '/api/data-quality/summary',
    '/api/data/catalog/recipes', '/api/data/inventory/recipes', '/api/ingredients/search',
    '/api/data/inventory', '/api/data/status', '/api/meal-records',
    '/api/reports/nutrition', '/api/reports/nutrition/needs',
    '/api/reports/period/weekly', '/api/reports/period/monthly',
    '/api/members', '/api/households', '/api/meal-reminders',
    '/api/recommendation-conversations',
    '/api/purchase-suggestions', '/api/nutrition', '/api/fridges/latest-photos',
})


def accepts(data, *, allow_login=False):
    if not isinstance(data, tuple) or len(data) != 8 or not isinstance(data[1], str):
        return False
    if allow_login and data[0] == 'POST' and data[1] in {'/api/auth/login', '/api/auth/account-login'}:
        return data[2] == '' and isinstance(data[3], bytes) and len(data[3]) <= 16384
    return (data[0] == 'GET' and (data[1] in PATHS or re.fullmatch(
                rf'/api/(?:households/{ENTITY_ID_PATTERN}(?:/members)?|'
                r'data/catalog/recipes/[A-Za-z0-9_:.-]{1,160}|'
                rf'meal-records/{ENTITY_ID_PATTERN}(?:/feedback)?|'
                r'recommendations/[a-fA-F0-9-]{36}|'
                r'cooking-sessions/[a-fA-F0-9-]{36}|'
                r'recipes/[A-Za-z0-9_:.-]{1,160}/instructions)', data[1]))
            and data[3] == b'')


def serve(pipe):
    logging.disable(logging.CRITICAL)
    try:
        # Only this read process opts in; the outer inference/write runtime's
        # connection policy stays unchanged.
        os.environ['KINI_DB_REUSE'] = '1'
        from app.b_runtime import internal_app, settings
        app = internal_app(settings()[0])
        while True:
            data = pipe.recv()
            response = result = client = None
            try:
                if data is None:
                    from contextlib import closing
                    from app.services.recommendation_repository import open_db
                    with closing(open_db()) as db:
                        db.execute('SELECT 1')
                    pipe.send((True, True))
                    continue
                if not accepts(data, allow_login=True):
                    raise ValueError('unsupported_read')
                method, path, query, body, authorization, cookie, secure, content_type = data
                # A new client/context on each read rechecks token version, RLS
                # and consent. No cookies survive between requests/accounts.
                with app.test_client(use_cookies=False) as client:
                    response = client.open(path + ('?' + query if query else ''),
                        method=method, data=body, content_type=content_type,
                        base_url='https://localhost' if secure else 'http://localhost',
                        headers={'Authorization': authorization, 'Cookie': cookie})
                    result = (response.get_json(silent=True), response.status_code,
                              response.headers.getlist('Set-Cookie'))
                pipe.send((True, result))
            except Exception:
                pipe.send((False, None))
            finally:
                data = response = result = client = body = authorization = cookie = None
                method = path = query = secure = content_type = None
    except (EOFError, BrokenPipeError, OSError):
        pass
    finally:
        pipe.close()


class ReadWorker:
    def __init__(self):
        self.process = self.pipe = None

    def close(self):
        if self.process:
            if self.process.is_alive():
                self.process.terminate()
            self.process.join(timeout=.2)
            if self.process.is_alive():
                self.process.kill()
                self.process.join(timeout=.2)
            self.process.close()
        if self.pipe:
            self.pipe.close()
        self.process = self.pipe = None

    def call(self, data, timeout):
        started = time.monotonic()
        try:
            if self.process is None or not self.process.is_alive():
                self.close()
                context = mp.get_context('spawn')
                self.pipe, child = context.Pipe()
                self.process = context.Process(target=serve, args=(child,), daemon=True)
                self.process.start()
                child.close()
            self.pipe.send(data)
            if not self.pipe.poll(max(0, timeout - (time.monotonic() - started))):
                self.close()
                raise TimeoutError('read_deadline')
            success, result = self.pipe.recv()
            if not success:
                self.close()
                raise RuntimeError('read_unavailable')
            return result
        except TimeoutError:
            raise
        except (EOFError, BrokenPipeError, OSError):
            self.close()
            raise RuntimeError('read_unavailable') from None


class ReadPool:
    def __init__(self, size=2):
        self.workers = [ReadWorker() for _ in range(size)]
        self.available = queue.Queue(maxsize=size)
        for worker in self.workers:
            self.available.put_nowait(worker)

    def call(self, data, *, timeout):
        if not accepts(data, allow_login=True):
            raise ValueError('unsupported_read')
        deadline = time.monotonic() + max(0, min(timeout, 30))
        try:
            worker = self.available.get(timeout=max(0, deadline - time.monotonic()))
        except queue.Empty:
            raise TimeoutError('read_deadline') from None
        try:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError('read_deadline')
            return worker.call(data, remaining)
        finally:
            self.available.put_nowait(worker)

    def close(self):
        for worker in self.workers:
            worker.close()

    def warm(self, timeout=12):
        """Startup only: prepare apps/connections with SELECT 1, no family data."""
        deadline = time.monotonic() + timeout
        for worker in self.workers:
            worker.call(None, max(0, deadline - time.monotonic()))


pool = ReadPool()
atexit.register(pool.close)
