"""사전 다운로드된 faster-whisper 모델로 음성을 로컬 전사한다."""
from __future__ import annotations

import os
import math
import re
from pathlib import Path
from threading import Lock

from .errors import ServiceError


PROJECT_ROOT = Path(__file__).resolve().parents[2]
_model = None
_model_key: tuple[str, str, str, int, int] | None = None
_model_lock = Lock()

# Vocabulary only, not a suggested answer or an expected test sentence.
COOKING_HOTWORDS = (
    '식이섬유, 단백질, 나트륨, 탄수화물, 브로콜리, 조리 시간, '
    '소금, 설탕, 달걀, 계란, 두부, 땅콩, 닭가슴살, 간장, 양파, 대파, '
    '그램, 킬로그램, 밀리리터, 큰술, 작은술, 개, 알, 한 모, 한 스푼, '
    '넣었어, 추가했어, 뺐어, 취소, 정정, 일시정지, 재개, '
    '다음 단계, 스텝, 조리 기준, 자작하게, 노릇하게, 쉽게, 설명, 예시, 예를 들어'
)


def _path_from_env(name: str, default: str) -> Path:
    value = os.getenv(name, default)
    path = Path(value)
    return path if path.is_absolute() else PROJECT_ROOT / path


def _settings() -> tuple[str, str, str, Path]:
    model_name = os.getenv("LOCAL_STT_MODEL", "small").strip() or "small"
    device = os.getenv("LOCAL_STT_DEVICE", "cpu").strip() or "cpu"
    compute_type = os.getenv("LOCAL_STT_COMPUTE_TYPE", "").strip() or (
        "float16" if device == "cuda" else "int8"
    )
    model_dir = _path_from_env("LOCAL_STT_MODEL_DIR", "models/stt") / model_name
    return model_name, device, compute_type, model_dir


def _cpu_threads(device: str) -> int:
    default = max(1, min(2, os.cpu_count() or 1))
    if device != 'cpu':
        return default
    value = os.getenv('LOCAL_STT_CPU_THREADS', '').strip()
    if not value:
        return default
    try:
        threads = int(value)
    except ValueError:
        raise ServiceError('로컬 Whisper CPU 스레드 수를 확인해 주세요.') from None
    if not 1 <= threads <= (os.cpu_count() or 1):
        raise ServiceError('로컬 Whisper CPU 스레드 수를 확인해 주세요.')
    return threads


def _load_model(*, workers=1):
    """모델은 프로세스당 한 번만 로드하며 절대로 런타임 다운로드하지 않는다."""
    global _model, _model_key
    model_name, device, compute_type, model_dir = _settings()
    threads = _cpu_threads(device)
    key = (str(model_dir), device, compute_type, workers, threads)
    if _model is not None and _model_key == key:
        return _model

    with _model_lock:
        if _model is not None and _model_key == key:
            return _model
        if not (model_dir / "model.bin").is_file():
            raise ServiceError(
                f"로컬 Whisper '{model_name}' 모델이 준비되지 않았습니다. "
                "모델 준비 스크립트를 실행한 뒤 다시 시도해 주세요."
            )
        try:
            from faster_whisper import WhisperModel

            if device == "cuda":
                import ctranslate2
                if ctranslate2.get_cuda_device_count() < 1:
                    raise ServiceError("Whisper가 NVIDIA GPU를 찾지 못했습니다. 서버의 GPU 연결과 드라이버를 확인해 주세요.")

            model = WhisperModel(
                str(model_dir),
                device=device,
                compute_type=compute_type,
                local_files_only=True,
                num_workers=workers,
                cpu_threads=threads,
            )
            if device == "cuda":
                if model.model.device != "cuda":
                    raise ServiceError("Whisper가 요청한 GPU에서 실행되지 않았습니다.")
                # Trigger lazy CUDA library loading before accepting any user audio.
                _probe_inference(model)
            _model, _model_key = model, key
            return _model
        except ServiceError:
            raise
        except ImportError as exc:
            raise ServiceError("로컬 Whisper 의존성이 설치되지 않았습니다. requirements.txt를 설치해 주세요.") from exc
        except Exception as exc:
            if device == "cuda":
                raise ServiceError("Whisper GPU 실행에 실패했습니다. 모델 파일, CUDA 라이브러리와 연산 설정을 확인해 주세요.") from exc
            raise ServiceError("로컬 Whisper 모델을 불러오지 못했습니다. 모델 파일과 CPU 설정을 확인해 주세요.") from exc


def _probe_inference(model):
    """Exercise both encoder and decoder with synthetic silence, without VAD skipping it."""
    import numpy as np

    segments, _ = model.transcribe(
        np.zeros(16000, dtype=np.float32), language="ko", vad_filter=False,
        beam_size=1, temperature=0, max_new_tokens=4, condition_on_previous_text=False,
    )
    for _ in segments:
        pass


def transcribe_audio(audio_path: Path) -> str:
    if not audio_path.is_file():
        raise ServiceError("업로드한 음성 파일을 찾을 수 없습니다.")
    return _transcribe(audio_path)


def transcribe_audio_bytes(data: bytes, *, model=None) -> str:
    """Decode from memory; no raw recording is written to the filesystem."""
    from io import BytesIO
    if not isinstance(data, bytes) or not 0 < len(data) <= 2*1024*1024:
        raise ServiceError('음성 데이터 크기를 확인해 주세요.')
    with BytesIO(data) as audio:
        return _transcribe(audio, model=model)


def _checked_transcript(text: str) -> str:
    """Reject unusable whole utterances, then normalize one reviewed food word.

    This is not a silence detector or fuzzy ingredient matcher. Known food
    spelling normalization does not assign an ingredient ID or bypass catalog,
    negation, safety, quantity or confirmation checks in downstream services.
    """
    uncertain='음성에서 확실한 발화를 확인하지 못했습니다. 기존 조건을 유지하고 다시 말씀해 주세요.'
    if '\ufffd' in text:
        raise ServiceError(uncertain)
    tokens=re.findall(r'[가-힣A-Za-z0-9]+',text.casefold())
    if len(tokens)>=8:
        # A contiguous 1~4 token phrase repeated at least four times and
        # dominating the output is unreliable, even if model confidence is high.
        for width in range(1,5):
            for start in range(len(tokens)-width*4+1):
                end=start+width
                while end+width<=len(tokens) and tokens[end:end+width]==tokens[start:start+width]:
                    end+=width
                if end-start>=width*4 and end-start>=len(tokens)*0.6:
                    raise ServiceError(uncertain)
    # Exact reviewed ASR variant only, bounded by a full noun and a known
    # particle. Never rewrite a compound, a number, a negation or an unknown name.
    return re.sub(r'(?<![가-힣A-Za-z0-9_])드로콜리'
        r'(?=(?:에는|에서|으로|은|는|을|를|이|가|도|만|에|로)?(?:$|[\s,.!?。！？:：]))',
        '브로콜리',text)


def _transcribe(audio_source, *, model=None) -> str:
    try:
        if model is None:
            model = _load_model()
        segments, _info = model.transcribe(
            str(audio_source) if isinstance(audio_source, Path) else audio_source,
            language="ko",
            beam_size=5,
            vad_filter=True,
            hotwords=COOKING_HOTWORDS,
            temperature=0,
            condition_on_previous_text=False,
        )
        parts=[]
        for segment in segments:
            text=segment.text.strip()
            if not text: continue
            no_speech=getattr(segment,'no_speech_prob',0.)
            logprob=getattr(segment,'avg_logprob',0.)
            # Reject the whole utterance, never omit an uncertain segment that
            # could contain a negation and apply the remaining words instead.
            if (not math.isfinite(no_speech) or not math.isfinite(logprob)
                    or (no_speech >= 0.35 and logprob <= -0.6)):
                raise ServiceError('음성에서 확실한 발화를 확인하지 못했습니다. 기존 조건을 유지하고 다시 말씀해 주세요.')
            parts.append(_checked_transcript(text))
        transcript = " ".join(parts).strip()
    except ServiceError:
        raise
    except Exception as exc:
        raise ServiceError("음성 파일을 전사하지 못했습니다. 지원 형식과 오디오 내용을 확인해 주세요.") from exc
    if not transcript:
        raise ServiceError("음성에서 전사할 내용을 찾지 못했습니다. 더 선명한 한국어 음성 파일을 사용해 주세요.")
    return _checked_transcript(transcript)


def _transcription_worker(sender, data):
    import logging
    logging.disable(logging.CRITICAL)
    try:
        text = transcribe_audio_bytes(data)
        if not 0 < len(text) <= 1000:
            raise ValueError('invalid transcription length')
        sender.send(('ok', text))
    except Exception:
        sender.send(('error', None))
    finally:
        sender.close()


def transcribe_bytes_bounded(data, *, timeout_seconds=12):
    """Main app uses a disposable worker; B already supplies a 15s worker.

    B workers are daemonic and cannot spawn children. Their outer request
    deadline kills inference directly, with no temporary audio file to leak.
    """
    import multiprocessing as mp
    import time
    if mp.current_process().daemon:
        return transcribe_audio_bytes(data)
    context = mp.get_context('spawn')
    receiver, sender = context.Pipe(duplex=False)
    process = context.Process(target=_transcription_worker,args=(sender,data),daemon=True)
    started = time.monotonic()
    try:
        process.start(); sender.close()
        if not receiver.poll(max(0,min(15,timeout_seconds)-(time.monotonic()-started))):
            raise TimeoutError('transcription timeout')
        status, text = receiver.recv()
        if status!='ok':
            raise ServiceError('음성을 인식하지 못했습니다.')
        return text
    finally:
        if process.pid:
            if process.is_alive(): process.terminate()
            process.join(timeout=.2)
            if process.is_alive():
                process.kill(); process.join(timeout=.2)
        receiver.close(); sender.close()


if __name__ == "__main__":
    # Offline deployment check. No API, account or database access.
    try:
        loaded = _load_model()
        if _settings()[1] != "cuda":
            _probe_inference(loaded)
        print(f"Whisper OK device={loaded.model.device} compute={loaded.model.compute_type}")
    except ServiceError as error:
        raise SystemExit(str(error)) from None
