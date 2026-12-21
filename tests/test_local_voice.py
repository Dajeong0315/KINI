from io import BytesIO

import pytest

import app.main as main
from app.services.errors import ServiceError
from app.services import local_stt, local_tts


def test_cooking_units_have_explicit_korean_narration_without_rewriting_other_text():
    assert local_tts.cooking_speech_text('200°C에서 고구마100g, 물 250ml, 소금 0.5g을 30분 굽는다.') == '이백 도에서 고구마 백 그램, 물 이백오십 밀리리터, 소금 영 점 오 그램을 30분 굽는다.'
    assert local_tts.cooking_speech_text('-20℃, 1.5kg, 0mg, 10000g')=='영하 이십 도, 일 점 오 킬로그램, 영 밀리그램, 일만 그램'
    assert local_tts.cooking_speech_text('2개, 약간, 식사량 1.5, food100g')=='2개, 약간, 식사량 1.5, food100g'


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


def test_whisper_cpu_threads_are_explicitly_tunable_without_changing_cuda(monkeypatch):
    monkeypatch.setattr(local_stt.os, 'cpu_count', lambda: 20)
    monkeypatch.delenv('LOCAL_STT_CPU_THREADS', raising=False)
    assert local_stt._cpu_threads('cpu') == 2
    monkeypatch.setenv('LOCAL_STT_CPU_THREADS', '')
    assert local_stt._cpu_threads('cpu') == 2
    monkeypatch.setenv('LOCAL_STT_CPU_THREADS', '8')
    assert local_stt._cpu_threads('cpu') == 8
    assert local_stt._cpu_threads('cuda') == 2
    for invalid in ('0', '21', 'many'):
        monkeypatch.setenv('LOCAL_STT_CPU_THREADS', invalid)
        with pytest.raises(ServiceError, match='CPU 스레드'):
            local_stt._cpu_threads('cpu')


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
            assert kwargs['hotwords']==local_stt.COOKING_HOTWORDS
            assert kwargs['temperature']==0 and kwargs['condition_on_previous_text'] is False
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


@pytest.mark.parametrize('no_speech,logprob',[(0.37,-0.67),(0.35,-0.6),(float('nan'),-0.2),(0.1,float('inf'))])
def test_uncertain_speech_never_applies_a_partial_transcript(monkeypatch,no_speech,logprob):
    from types import SimpleNamespace
    streams=[]
    class Model:
        def transcribe(self,audio,**kwargs):
            streams.append(audio)
            return iter([SimpleNamespace(text='식이섬유 많은 메뉴',no_speech_prob=0.01,avg_logprob=-0.2),
                SimpleNamespace(text='늘리지 마',no_speech_prob=no_speech,avg_logprob=logprob)]),None
    monkeypatch.setattr(local_stt,'_load_model',lambda:Model())
    with pytest.raises(ServiceError,match='확실한 발화'):
        local_stt.transcribe_audio_bytes(b'synthetic audio')
    assert streams[0].closed


def test_short_clear_command_and_empty_vad_result(monkeypatch):
    from types import SimpleNamespace
    class Model:
        def transcribe(self,audio,**kwargs):
            return iter([SimpleNamespace(text='그만',no_speech_prob=0.22,avg_logprob=-0.62)]),None
    monkeypatch.setattr(local_stt,'_load_model',lambda:Model())
    assert local_stt.transcribe_audio_bytes(b'synthetic audio')=='그만'
    monkeypatch.setattr(Model,'transcribe',lambda *_args,**_kwargs:(iter([]),None))
    with pytest.raises(ServiceError,match='전사할 내용'):
        local_stt.transcribe_audio_bytes(b'synthetic audio')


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


@pytest.mark.parametrize('text',[
    ', '.join(['롤']*54),
    '소금 넣어 '*6,
    '소금 2g 넣었어. '+', '.join(['롤']*20),
    '계란 � 알 넣었어',
])
def test_hallucinated_repetition_or_missing_characters_reject_whole_audio(monkeypatch,text):
    from types import SimpleNamespace
    class Model:
        def transcribe(self,audio,**kwargs):
            return iter([SimpleNamespace(text=text,no_speech_prob=0.01,avg_logprob=-0.1)]),None
    monkeypatch.setattr(local_stt,'_load_model',lambda:Model())
    with pytest.raises(ServiceError,match='확실한 발화'):
        local_stt.transcribe_audio_bytes(b'synthetic audio')


@pytest.mark.parametrize('text',[
    '롤 하나 넣었어', '소금 소금 두 번 말했어',
    '소금 2g 넣고 설탕 3g 넣고 두부 반 모 넣었어',
    '소금 말고 설탕', '그건 취소해',
])
def test_short_commands_and_real_multi_ingredient_speech_remain_intact(monkeypatch,text):
    from types import SimpleNamespace
    class Model:
        def transcribe(self,audio,**kwargs):
            return iter([SimpleNamespace(text=text,no_speech_prob=0.01,avg_logprob=-0.1)]),None
    monkeypatch.setattr(local_stt,'_load_model',lambda:Model())
    assert local_stt.transcribe_audio_bytes(b'synthetic audio')==text


@pytest.mark.parametrize('spoken,expected',[
    ('드로콜리는 빼고 두부로 바꿔줘','브로콜리는 빼고 두부로 바꿔줘'),
    ('드로콜리 안 넣었어','브로콜리 안 넣었어'),
    ('드로콜리 20g 말고 30g','브로콜리 20g 말고 30g'),
    ('드로콜리소스 넣었어','드로콜리소스 넣었어'),
    ('생드로콜리는 빼줘','생드로콜리는 빼줘'),
])
def test_reviewed_food_spelling_keeps_boundaries_negation_and_numbers(monkeypatch,spoken,expected):
    from types import SimpleNamespace
    class Model:
        def transcribe(self,audio,**kwargs):
            return iter([SimpleNamespace(text=spoken,no_speech_prob=0.01,avg_logprob=-0.1)]),None
    monkeypatch.setattr(local_stt,'_load_model',lambda:Model())
    assert local_stt.transcribe_audio_bytes(b'synthetic audio')==expected


def test_repetition_split_across_segments_rejects_the_entire_utterance(monkeypatch):
    from types import SimpleNamespace
    class Model:
        def transcribe(self,audio,**kwargs):
            return iter([SimpleNamespace(text='롤 롤 롤',no_speech_prob=0.01,avg_logprob=-0.1) for _ in range(4)]),None
    monkeypatch.setattr(local_stt,'_load_model',lambda:Model())
    with pytest.raises(ServiceError,match='확실한 발화'):
        local_stt.transcribe_audio_bytes(b'synthetic audio')
