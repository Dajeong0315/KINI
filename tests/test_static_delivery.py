import gzip
import os
import re

from flask import Flask, url_for

from app.services.static_delivery import configure


def test_fingerprinted_static_assets_compress_and_keep_private_api_uncacheable(tmp_path):
    source = ('const publicAsset = "반복되는 공개 문자열";\n' * 100).encode()
    (tmp_path / 'app.js').write_bytes(source)
    app = Flask('assets', static_folder=str(tmp_path), static_url_path='/static')
    deliver = configure(app)
    @app.after_request
    def headers(response):
        response.headers['Cache-Control'] = 'no-store'
        return deliver(response)
    app.add_url_rule('/private', view_func=lambda: {'private': True})
    with app.test_request_context():
        path = url_for('static', filename='app.js')
    assert re.fullmatch(r'/static/app.js\?v=[a-f0-9]{16}', path)
    client = app.test_client()
    response = client.get(path, headers={'Accept-Encoding': 'gzip'})
    assert response.headers['Content-Encoding'] == 'gzip'
    assert gzip.decompress(response.data) == source
    assert len(response.data) < len(source)
    assert 'immutable' in response.headers['Cache-Control']
    assert 'Accept-Encoding' in response.headers['Vary']
    assert client.get('/private').headers['Cache-Control'] == 'no-store'
    assert client.get('/static/app.js?v=wrong').headers['Cache-Control'] == 'public, max-age=0, must-revalidate'
    assert client.get(path, headers={'Accept-Encoding': 'identity'}).data == source

    asset = tmp_path / 'app.js'
    initial = asset.stat()
    edited = source.replace(b'publicAsset', b'editedAsset')
    asset.write_bytes(edited)
    os.utime(asset, ns=(initial.st_atime_ns, initial.st_mtime_ns + 1_000_000_000))
    assert asset.stat().st_size == initial.st_size
    with app.test_request_context():
        new_path = url_for('static', filename='app.js')
    assert new_path != path
    response = client.get(new_path, headers={'Accept-Encoding': 'gzip'})
    assert 'immutable' in response.headers['Cache-Control']
    assert gzip.decompress(response.data) == edited
    assert client.get(path).headers['Cache-Control'] == 'public, max-age=0, must-revalidate'
