"""Reuse only transport connections, never AI inputs, results or clearances."""
import atexit
from contextlib import contextmanager
import os
import threading
import weakref

_local = threading.local()
_clients = weakref.WeakSet()
_lock = threading.Lock()


@contextmanager
def ranking_transport(timeout):
    import httpx
    pid = os.getpid()
    client = getattr(_local, 'client', None)
    if client is None or client.is_closed or getattr(_local, 'pid', None) != pid:
        client = httpx.Client(trust_env=False, timeout=timeout,
            limits=httpx.Limits(max_connections=2, max_keepalive_connections=1,
                                keepalive_expiry=30))
        _local.client, _local.pid = client, pid
        with _lock:
            _clients.add(client)
    # ChatOpenAI still sets the reviewed timeout on EACH request. Credentials,
    # schema, consent and budget reservation are rebuilt by the caller.
    try:
        yield client
    finally:
        client.cookies.clear()


def close_transports():
    with _lock:
        for client in list(_clients):
            client.close()
        _clients.clear()


atexit.register(close_transports)
