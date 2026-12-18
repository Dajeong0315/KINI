"""Prepared, killable refinement process; no conversation or authentication cache."""
import atexit
import logging
import multiprocessing as mp
import os
import threading
import time


def dialogue_process(pipe):
    logging.disable(logging.CRITICAL)
    try:
        from app.b_runtime import internal_app, settings
        # Import only; startup never transmits text or calls a paid model.
        if os.getenv('KINI_RECOMMENDATION_DIALOGUE_PROVIDER') == 'openai':
            import langchain_openai
        app = internal_app(settings()[0])
        while True:
            data = pipe.recv()
            response = result = None
            try:
                if data is None:
                    result = True
                else:
                    method, path, query, body, authorization, cookie, secure, content_type = data
                    if method != 'POST' or path != '/api/recommendations/refine':
                        raise ValueError()
                    # Fresh request context and DB connection: identity/auth_version,
                    # household RLS and explicit consent are checked on EVERY turn.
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
                data = response = result = body = authorization = cookie = client = None
                method = path = query = secure = content_type = None
    except (EOFError, BrokenPipeError, OSError):
        pass
    finally:
        pipe.close()


class DialogueWorker:
    def __init__(self):
        self.lock = threading.Lock()
        self.process = self.pipe = None

    def close(self):
        if self.process:
            if self.process.is_alive(): self.process.terminate()
            self.process.join(timeout=.2)
            if self.process.is_alive(): self.process.kill(); self.process.join(timeout=.2)
            self.process.close()
        if self.pipe: self.pipe.close()
        self.process = self.pipe = None

    def call(self, data=None, *, timeout=20):
        if data is not None and (not isinstance(data, tuple) or len(data) != 8 or
                data[:2] != ('POST', '/api/recommendations/refine') or
                not isinstance(data[3], bytes) or len(data[3]) > 16384):
            raise ValueError()
        if not self.lock.acquire(blocking=False): raise RuntimeError('dialogue_busy')
        started = time.monotonic()
        try:
            if self.process is None or not self.process.is_alive():
                self.close()
                context = mp.get_context('spawn')
                self.pipe, child = context.Pipe()
                self.process = context.Process(target=dialogue_process, args=(child,), daemon=True)
                self.process.start(); child.close()
            self.pipe.send(data)
            remaining = max(0, min(30, timeout) - (time.monotonic() - started))
            if not self.pipe.poll(remaining):
                self.close(); raise TimeoutError('dialogue_deadline')
            success, value = self.pipe.recv()
            if not success: raise RuntimeError('dialogue_unavailable')
            return value
        except TimeoutError:
            raise
        except (EOFError, BrokenPipeError, OSError):
            self.close(); raise RuntimeError('dialogue_unavailable') from None
        finally:
            self.lock.release()


worker = DialogueWorker()
atexit.register(worker.close)
