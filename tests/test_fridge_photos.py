"""Storage signing uses synthetic metadata and mocked HTTP only."""
import pytest
import requests

from app.services import fridge_photos as photos


@pytest.fixture
def storage(monkeypatch):
    monkeypatch.setenv('SUPABASE_URL', 'https://synthetic.supabase.co')
    monkeypatch.setenv('SUPABASE_SECRET_KEY', 'synthetic-server-key')


def test_short_lived_server_only_signing(storage, monkeypatch):
    def post(url, **kwargs):
        assert url == 'https://synthetic.supabase.co/storage/v1/object/sign/fridge-photos/fridge/capture.jpg'
        assert kwargs['json'] == {'expiresIn':120}
        assert kwargs['timeout'] == (3, 5)
        assert kwargs['allow_redirects'] is False
        assert kwargs['headers']['apikey'] == 'synthetic-server-key'
        return type('Response', (), {'status_code':200,
            'json':lambda self: {'signedURL':'/object/sign/fridge-photos/fridge/capture.jpg?token=synthetic'}})()
    monkeypatch.setattr(photos.requests, 'post', post)
    signed = photos.sign_photo('fridge/capture.jpg')
    assert signed == 'https://synthetic.supabase.co/storage/v1/object/sign/fridge-photos/fridge/capture.jpg?token=synthetic'
    assert 'server-key' not in signed


@pytest.mark.parametrize('value', ['https://evil.invalid/photo', '//evil.invalid/photo',
    '/object/sign/fridge-photos/other/capture.jpg?token=synthetic'])
def test_unexpected_storage_link_is_rejected(storage, monkeypatch, value):
    monkeypatch.setattr(photos.requests, 'post', lambda *a, **k: type('Response', (), {
        'status_code':200, 'json':lambda self:{'signedURL':value}})())
    with pytest.raises(photos.PhotoUnavailable):
        photos.sign_photo('fridge/capture.jpg')


def test_batch_crops_ignore_missing_unrequested_and_mismatched_links(storage, monkeypatch):
    paths = [f'F000001/c1/obj_{n}.jpg' for n in range(3)]
    signed = f'/object/sign/fridge-photos/{paths[0]}?token=synthetic'
    def post(url, **kwargs):
        assert url == 'https://synthetic.supabase.co/storage/v1/object/sign/fridge-photos'
        assert kwargs['json'] == {'expiresIn':120, 'paths':paths}
        assert kwargs['allow_redirects'] is False
        return type('Response', (), {'status_code':200, 'json':lambda self:[
            {'path':paths[0], 'signedURL':signed}, {'path':paths[1], 'signedURL':signed},
            {'path':paths[2], 'error':'missing'}, {'path':'other', 'signedURL':signed}]})()
    monkeypatch.setattr(photos.requests, 'post', post)
    assert photos.sign_crops(paths) == {paths[0]:'https://synthetic.supabase.co/storage/v1'+signed}


def test_storage_timeout_is_sanitized(storage, monkeypatch):
    def post(*args, **kwargs):
        raise requests.Timeout('synthetic-server-key private-request')
    monkeypatch.setattr(photos.requests, 'post', post)
    with pytest.raises(photos.PhotoUnavailable) as error:
        photos.sign_photo('fridge/capture.jpg')
    assert 'server-key' not in str(error.value)


def test_missing_key_never_calls_storage(storage, monkeypatch):
    monkeypatch.delenv('SUPABASE_SECRET_KEY')
    monkeypatch.setattr(photos.requests, 'post', lambda *a, **k: pytest.fail('must not call storage'))
    with pytest.raises(photos.PhotoUnavailable):
        photos.sign_photo('fridge/capture.jpg')


def test_deployed_runtime_forwards_photo_get_and_disables_caching(monkeypatch):
    import app.b_runtime as runtime
    monkeypatch.setenv('KINI_DB_CONTRACT', 'lg_kini_v2')
    monkeypatch.setattr(runtime, 'settings', lambda: ('synthetic-fake', 'synthetic-sqlite', 20))
    calls = []
    monkeypatch.setattr(runtime, 'bounded', lambda operation, args, budget:
        (calls.append((operation, args)) or ({'photos':[]}, 200)))
    client = runtime.create_app().test_client()
    response = client.get('/api/fridges/latest-photos', headers={'Authorization':'Bearer synthetic'})
    assert response.status_code == 200 and response.json == {'photos':[]}
    assert response.headers['Cache-Control'] == 'no-store'
    assert response.headers['Pragma'] == 'no-cache'
    assert calls[-1][0] == 'http'
    assert calls[-1][1][1] == '/api/fridges/latest-photos'
    assert calls[-1][1][4] == 'Bearer synthetic'
    assert client.post('/api/fridges/latest-photos', json={}).status_code == 404


def test_new_secret_key_is_not_sent_as_a_user_jwt(storage, monkeypatch):
    key = 'sb_secret_test_only_not_a_real_key'
    monkeypatch.setenv('SUPABASE_SECRET_KEY', key)
    def post(url, **kwargs):
        assert kwargs['headers'] == {'apikey': key}
        assert kwargs['allow_redirects'] is False
        return type('Response', (), {'status_code': 200, 'json': lambda self: {
            'signedURL': '/object/sign/fridge-photos/fridge/capture.jpg?token=synthetic'}})()
    monkeypatch.setattr(photos.requests, 'post', post)
    assert photos.sign_photo('fridge/capture.jpg').startswith('https://synthetic.supabase.co/')


def test_legacy_key_keeps_its_existing_authorization_header(storage, monkeypatch):
    def post(url, **kwargs):
        assert kwargs['headers'] == {'apikey': 'synthetic-server-key',
                                    'Authorization': 'Bearer synthetic-server-key'}
        return type('Response', (), {'status_code': 200, 'json': lambda self: {
            'signedURL': '/object/sign/fridge-photos/fridge/capture.jpg?token=synthetic'}})()
    monkeypatch.setattr(photos.requests, 'post', post)
    photos.sign_photo('fridge/capture.jpg')


def test_pending_copy_preserves_the_vision_source_and_rejects_other_paths(storage, monkeypatch):
    from io import BytesIO
    from uuid import uuid4
    key = str(uuid4())
    source = {'fridge_id':'F000001', 'capture':'capture', 'bucket':'fridge-photos',
              'path':'F000001/capture/obj_0.jpg'}
    contents = b'\xff\xd8\xffsynthetic\xff\xd9'
    class Response:
        status_code = 200
        raw = BytesIO(contents)
        def __enter__(self): return self
        def __exit__(self, *args): pass
    def get(url, **kwargs):
        assert url == 'https://synthetic.supabase.co/signed' and not kwargs['allow_redirects']
        return Response()
    def upload(url, **kwargs):
        assert kwargs['data'] == contents and kwargs['headers']['Content-Type'] == 'image/jpeg'
        assert url.startswith('https://synthetic.supabase.co/storage/v1/object/fridge-photos/F000001/pending/')
        return Response()
    monkeypatch.setattr(photos, 'sign_photo', lambda path: 'https://synthetic.supabase.co/signed')
    monkeypatch.setattr(photos.requests, 'get', get)
    monkeypatch.setattr(photos.requests, 'post', upload)
    monkeypatch.setattr(photos.requests, 'delete', lambda *a,**kw: pytest.fail('must not delete'))
    path = photos.copy_crop(source, key)
    assert photos.valid_copy('F000001', key, path)
    photos.remove_copy('F000001', key, source['path'])
    photos.remove_copy('F000002', key, path)
    photos.remove_copy('F000001', str(uuid4()), path)
    Response.raw = BytesIO(b'not a jpeg')
    with pytest.raises(photos.PhotoUnavailable):
        photos.copy_crop(source, key)
