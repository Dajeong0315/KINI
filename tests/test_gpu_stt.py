"""Exercise the private speech boundary without hardware, accounts or paid APIs."""
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
import secrets
import threading
from types import SimpleNamespace

import pytest
from werkzeug.serving import make_server

from app import b_runtime
from app.services import gpu_stt, local_stt, read_request_worker
from app.services.errors import ServiceError


@pytest.fixture
def gpu(monkeypatch):
    monkeypatch.setenv("KINI_GPU_STT_TOKEN", secrets.token_urlsafe(32))
    monkeypatch.setenv("KINI_GPU_STT_ENABLED", "1")
    monkeypatch.setenv("KINI_GPU_STT_MODEL", "small")
    monkeypatch.setenv("LOCAL_STT_MODEL", "small")
    monkeypatch.setenv("LOCAL_STT_DEVICE", "cuda")
    monkeypatch.delenv("LOCAL_STT_COMPUTE_TYPE", raising=False)
    model = SimpleNamespace(model=SimpleNamespace(device="cuda", compute_type="float16"))
    def load(*, workers):
        assert workers == 2
        return model
    monkeypatch.setattr(local_stt, "_load_model", load)
    return gpu_stt.create_app()


def test_no_accidental_remote_or_cleartext(monkeypatch):
    monkeypatch.setenv("KINI_GPU_STT_ENABLED", "0")
    assert gpu_stt.configured_endpoint() is None
    monkeypatch.setenv("KINI_GPU_STT_ENABLED", "1")
    monkeypatch.setenv("KINI_GPU_STT_TOKEN", secrets.token_urlsafe(32))
    for base in ("", "http://example.net", "https://user@example.net", "https://example.net/?key=a"):
        monkeypatch.setenv("KINI_GPU_STT_BASE_URL", base)
        with pytest.raises(RuntimeError):
            gpu_stt.configured_endpoint()
    monkeypatch.setenv("KINI_GPU_STT_BASE_URL", "https://speech.example.net")
    monkeypatch.delenv("KINI_GPU_STT_TOKEN")
    with pytest.raises(RuntimeError):
        gpu_stt.configured_endpoint()


def test_gpu_is_explicit_and_probe_must_finish(monkeypatch, tmp_path):
    import ctranslate2
    import faster_whisper
    monkeypatch.setattr(local_stt, "_model", None)
    monkeypatch.setattr(local_stt, "_model_key", None)
    monkeypatch.setenv("LOCAL_STT_MODEL_DIR", str(tmp_path))
    monkeypatch.setenv("LOCAL_STT_MODEL", "small")
    (tmp_path / "small").mkdir()
    (tmp_path / "small" / "model.bin").touch()
    monkeypatch.delenv("LOCAL_STT_DEVICE", raising=False)
    monkeypatch.delenv("LOCAL_STT_COMPUTE_TYPE", raising=False)
    assert local_stt._settings()[1:3] == ("cpu", "int8")
    monkeypatch.setenv("LOCAL_STT_DEVICE", "cuda")
    assert local_stt._settings()[1:3] == ("cuda", "float16")
    monkeypatch.setattr(ctranslate2, "get_cuda_device_count", lambda: 0)
    with pytest.raises(ServiceError, match="NVIDIA"):
        local_stt._load_model()
    monkeypatch.setattr(ctranslate2, "get_cuda_device_count", lambda: 1)
    def decode():
        raise RuntimeError("failed lazy GPU inference")
        yield
    def fake_model(*args, **kwargs):
        assert kwargs["local_files_only"] and kwargs["num_workers"] == 2
        return SimpleNamespace(model=SimpleNamespace(device="cuda"),
                               transcribe=lambda *a, **kw: (decode(), None))
    monkeypatch.setattr(faster_whisper, "WhisperModel", fake_model)
    with pytest.raises(ServiceError, match="GPU"):
        local_stt._load_model(workers=2)
    assert local_stt._model is None


def test_gpu_api_validates_before_inference(gpu, monkeypatch):
    client = gpu.test_client()
    assert client.get("/health/ready").json["device"] == "cuda"
    monkeypatch.setattr(local_stt, "transcribe_audio_bytes", lambda *a, **kw: pytest.fail("unexpected STT"))
    assert client.post(gpu_stt.PATH, data=b"invalid").status_code == 401
    def post(audio, mime):
        return client.post(gpu_stt.PATH, headers={"Authorization": "Bearer " + gpu_stt._token()},
                           data={"file": (BytesIO(audio), "a.wav", mime), "language": "ko", "model": "small"})
    assert post(b"audio", "text/plain").status_code == 415
    assert post(b"a" * (gpu_stt.LIMIT + 1), "audio/wav").status_code == 413


@pytest.mark.parametrize("status,body", [(307, b'{"text":"redirect"}'), (200, b'{"text":""}'),
                                         (200, b'a' * 8193), (503, b'{}')])
def test_bad_gpu_responses_never_replay_audio(gpu, monkeypatch, status, body):
    import requests
    sent = []
    def post(self, url, **kwargs):
        assert kwargs["allow_redirects"] is False and not self.trust_env
        sent.append(url)
        response = requests.Response()
        response.status_code = status
        response.raw = SimpleNamespace(read=lambda *a, **kw: body, close=lambda: None)
        return response
    monkeypatch.setattr(requests.Session, "post", post)
    with pytest.raises((ServiceError, ValueError)):
        gpu_stt.transcribe("https://speech.example.net", b"audio", "audio/wav", 10)
    assert len(sent) == 1


def test_timeout_does_not_retry(gpu, monkeypatch):
    import requests
    calls = []
    def timeout(self, url, **kwargs):
        calls.append(kwargs["timeout"])
        raise requests.Timeout()
    monkeypatch.setattr(requests.Session, "post", timeout)
    with pytest.raises(TimeoutError):
        gpu_stt.transcribe("https://speech.example.net", b"audio", "audio/wav", 3)
    assert calls == [(1, 2)]


def test_b_to_private_stt_two_slots_with_isolated_auth(gpu, monkeypatch):
    actual = []
    both = threading.Barrier(3)
    release = threading.Event()
    def recognize(audio, *, model):
        actual.append(audio)
        both.wait(timeout=8)
        assert release.wait(8)
        return "계란 빼줘"
    monkeypatch.setattr(local_stt, "transcribe_audio_bytes", recognize)
    @gpu.before_request
    def check_scope():
        from flask import request
        if request.method == "POST":
            assert not request.args and not request.cookies
            assert request.headers["Authorization"] == "Bearer " + gpu_stt._token()
            assert set(request.form) == {"model", "language", "response_format"}
            assert isinstance(request.files["file"].stream, BytesIO)

    def authorize(args, *, timeout):
        assert args[0] == "speech_authorize" and args[3] == b"authorize"
        if args[4] != "Bearer synthetic":
            return {"error": "unauthorized"}, 401, []
        return {"source_request_id": "RC000001"}, 200, []
    monkeypatch.setenv("KINI_DB_CONTRACT", "lg_kini_v2")
    monkeypatch.setenv("KINI_PERSISTENT_READS", "1")
    monkeypatch.setenv("KINI_PERSISTENT_SPEECH", "0")
    monkeypatch.setattr(b_runtime, "settings", lambda: ("rules-only", "synthetic-sqlite", 20))
    monkeypatch.setattr(read_request_worker.pool, "call", authorize)
    with make_server("127.0.0.1", 0, gpu, threaded=True) as server:
        monkeypatch.setenv("KINI_GPU_STT_BASE_URL", f"http://127.0.0.1:{server.server_port}")
        app = b_runtime.create_app()
        def send(data, auth="Bearer synthetic"):
            return app.test_client().post(b_runtime.VOICE_TRANSCRIBE_PATH + "?request_id=RC000001",
                                          headers={"Authorization": auth}, data=data, content_type="audio/webm")
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            assert send(b"unauthorized", "").status_code == 401 and not actual
            with ThreadPoolExecutor(max_workers=2) as pool:
                calls = [pool.submit(send, data) for data in (b"first", b"second")]
                try:
                    both.wait(timeout=8)
                    assert send(b"third").status_code == 503
                finally:
                    release.set()
                for call in calls:
                    assert call.result().json == {"source_request_id": "RC000001", "transcript": "계란 빼줘"}
            assert sorted(actual) == [b"first", b"second"]
        finally:
            server.shutdown()
            thread.join(timeout=2)
