from io import BytesIO

import pytest

import app.main as main
from app.services.errors import ServiceError
from app.services import local_stt, local_tts


def test_voice_file_test_page_uses_existing_upload_route():
    response = main.app.test_client().get("/voice-test")
    assert response.status_code == 200
    page = response.get_data(as_text=True)
    assert 'action="/api/voice"' in page
    assert "음성 인식 결과" in page


def test_voice_route_passes_local_stt_transcript_to_existing_safety_pipeline(monkeypatch):
    received_paths = []

    def fake_transcribe(path):
        received_paths.append(path)
        return "떡 먹어도 안전해?"

    monkeypatch.setattr(main, "transcribe_audio", fake_transcribe)
    monkeypatch.setattr(
        main,
        "ask_ollama",
        lambda *_: (_ for _ in ()).throw(AssertionError("안전 질문은 Ollama를 호출하면 안 됩니다.")),
    )
    client = main.app.test_client()
    response = client.post(
        "/api/voice",
        data={"audio": (BytesIO(b"fake wav bytes"), "question.wav")},
        content_type="multipart/form-data",
    )

    assert response.status_code == 200
    assert received_paths
    assert response.json["transcript"] == "떡 먹어도 안전해?"
    assert response.json["answer_source"] == "inventory"
    assert "냄새·색·점액을 확인하고 의심되면 버리세요" in response.json["answer"]


def test_tts_route_returns_local_wav_url(monkeypatch):
    monkeypatch.setattr(main, "synthesize_speech", lambda _text: "reply-local.wav")
    client = main.app.test_client()
    response = client.post("/api/tts", json={"text": "떡은 냉동실에 있습니다."})

    assert response.status_code == 200
    assert response.json["audio_url"] == "/audio/reply-local.wav"


def test_tts_route_returns_friendly_local_error(monkeypatch):
    monkeypatch.setattr(main, "synthesize_speech", lambda _text: (_ for _ in ()).throw(ServiceError("로컬 Piper 한국어 음성 모델이 준비되지 않았습니다.")))
    client = main.app.test_client()
    response = client.post("/api/tts", json={"text": "테스트"})

    assert response.status_code == 400
    assert "로컬 Piper" in response.json["error"]


def test_local_stt_missing_model_is_friendly(monkeypatch, tmp_path):
    monkeypatch.setattr(local_stt, "_settings", lambda: ("small", "cpu", "int8", tmp_path / "small"))
    local_stt._model = None
    local_stt._model_key = None
    with pytest.raises(ServiceError, match="로컬 Whisper.*준비되지 않았습니다"):
        local_stt._load_model()


def test_local_tts_missing_voice_is_friendly(monkeypatch, tmp_path):
    monkeypatch.setattr(local_tts, "_voice_model_path", lambda: tmp_path / "ko_KR-kss-medium.onnx")
    local_tts._voice = None
    local_tts._voice_path = None
    with pytest.raises(ServiceError, match="로컬 Piper.*준비되지 않았습니다"):
        local_tts._load_voice()


def test_stt_accepts_memory_audio_and_closes_it_on_success_and_failure(monkeypatch):
    from types import SimpleNamespace
    streams=[]
    class Model:
        def transcribe(self,audio,**kwargs):
            streams.append(audio)
            assert isinstance(audio,BytesIO) and audio.read()==b'synthetic audio'
            return iter([SimpleNamespace(text='두부 넣어줘')]),None
    monkeypatch.setattr(local_stt,'_load_model',lambda:Model())
    assert local_stt.transcribe_audio_bytes(b'synthetic audio')=='두부 넣어줘'
    assert streams[0].closed
    class Broken:
        def transcribe(self,audio,**_):
            streams.append(audio)
            raise RuntimeError('raw provider detail')
    monkeypatch.setattr(local_stt,'_load_model',lambda:Broken())
    with pytest.raises(ServiceError):local_stt.transcribe_audio_bytes(b'synthetic audio')
    assert streams[-1].closed


def test_stt_deadline_terminates_worker_and_closes_pipes(monkeypatch):
    import multiprocessing as mp
    from types import SimpleNamespace
    class Pipe:
        closed=False
        def close(self):self.closed=True
        def poll(self,_):return False
    receiver,sender=Pipe(),Pipe()
    class Process:
        pid=None
        terminated=False
        def start(self):self.pid=123
        def is_alive(self):return not self.terminated
        def terminate(self):self.terminated=True
        def join(self,**_):pass
    process=Process()
    monkeypatch.setattr(mp,'get_context',lambda _:SimpleNamespace(Pipe=lambda **_:(receiver,sender),Process=lambda **_:process))
    with pytest.raises(TimeoutError):local_stt.transcribe_bytes_bounded(b'audio',timeout_seconds=1)
    assert process.terminated and receiver.closed and sender.closed
