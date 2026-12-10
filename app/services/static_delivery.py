"""Fingerprint and compress public assets; private/API responses stay no-store."""
from functools import lru_cache
import gzip
import hashlib
from pathlib import Path
from stat import S_ISREG

from flask import request


def configure(app):
    root = Path(app.static_folder).resolve()

    @lru_cache(maxsize=128)
    def content_hash(path, _file_stamp):
        return hashlib.sha256(path.read_bytes()).hexdigest()[:16]

    def fingerprint(filename):
        path = (root / filename).resolve()
        if not path.is_relative_to(root):
            return None
        try:
            info = path.stat()
            if S_ISREG(info.st_mode):
                return content_hash(path, (info.st_mtime_ns, info.st_size, info.st_ino))
        except OSError:
            return None
        return None

    @lru_cache(maxsize=16)
    def compressed(filename, version):
        return gzip.compress((root / filename).read_bytes(), compresslevel=5, mtime=0)

    @app.url_defaults
    def version_asset(endpoint, values):
        if endpoint == 'static' and 'filename' in values:
            version = fingerprint(values['filename'])
            if version:
                values.setdefault('v', version)

    def deliver(response):
        # Per-response compression only: never cache private JSON, cookies or
        # authentication tokens. List/report payloads contain repeated keys.
        if (request.path.startswith('/api/') and not request.path.startswith('/api/auth/')
                and request.method == 'GET' and response.status_code == 200
                and response.mimetype == 'application/json'
                and not response.is_streamed and not response.headers.getlist('Set-Cookie')
                and not response.headers.get('Content-Encoding')
                and not response.headers.get('Content-Range')):
            response.vary.add('Accept-Encoding')
            if (request.accept_encodings['gzip'] > 0
                    and 1024 <= (response.content_length or 0) <= 1024 * 1024):
                payload = gzip.compress(response.get_data(), compresslevel=5, mtime=0)
                if len(payload) < response.content_length:
                    response.set_data(payload)
                    response.headers['Content-Encoding'] = 'gzip'
                    response.headers.pop('ETag', None)
        if request.endpoint != 'static' or response.status_code not in (200, 304):
            return response
        filename = (request.view_args or {}).get('filename', '')
        version = fingerprint(filename)
        if not version:
            return response
        response.headers['Cache-Control'] = ('public, max-age=31536000, immutable'
            if request.args.get('v') == version else 'public, max-age=0, must-revalidate')
        if filename.endswith(('.js', '.css')):
            response.vary.add('Accept-Encoding')
            if (response.status_code == 200 and request.method == 'GET'
                    and request.accept_encodings['gzip'] > 0
                    and not response.headers.get('Content-Encoding')
                    and not response.headers.get('Content-Range')):
                payload = compressed(filename, version)
                if len(payload) < (response.content_length or 0):
                    response.direct_passthrough = False
                    response.set_data(payload)
                    response.headers['Content-Encoding'] = 'gzip'
                    # send_file's ETag describes the uncompressed representation.
                    response.headers.pop('ETag', None)
        return response
    return deliver
