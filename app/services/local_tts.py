"""사전 다운로드된 Piper 한국어 음성으로 WAV를 로컬 생성한다."""
from __future__ import annotations

import os
import re
import uuid
import wave
from io import BytesIO
from pathlib import Path
from threading import Lock

from .errors import ServiceError


PROJECT_ROOT = Path(__file__).resolve().parents[2]
OUTPUT_DIR = PROJECT_ROOT / "output" / "audio"
_voice = None
_voice_path: Path | None = None
_voice_lock = Lock()


def cooking_speech_text(text: str) -> str:
    """Pronounce explicit SI cooking units; never change displayed quantities.

    This only prepares our own narration. It does not repair STT transcripts,
    infer density, convert ingredient forms, or reinterpret a user's numbers.
    """
    digits='영일이삼사오육칠팔구'
    def integer(value):
        if value==0:return digits[0]
        groups=[]
        for divisor,label in ((10000,'만'),(1,'')):
            part,value=divmod(value,divisor)
            if not part:continue
            chunk=''
            for unit,suffix in ((1000,'천'),(100,'백'),(10,'십'),(1,'')):
                count,part=divmod(part,unit)
                if count:chunk+=('' if count==1 and suffix else digits[count])+suffix
            groups.append(chunk+label)
        return ''.join(groups)
    def replace(match):
        amount,unit=match.groups()
        whole,separator,fraction=amount.lstrip('-').partition('.')
        spoken=integer(int(whole))+(' 점 '+''.join(digits[int(d)] for d in fraction) if separator else '')
        temperature=unit in {'℃','°C','° C'} or unit.replace(' ','')=='°C'
        label='도' if temperature else {'kg':'킬로그램','mg':'밀리그램','g':'그램','ml':'밀리리터','mL':'밀리리터','L':'리터'}[unit]
        result=(('영하 ' if temperature else '마이너스 ') if amount.startswith('-') else '')+spoken+' '+label
        return (' ' if match.start() and re.fullmatch('[가-힣]',text[match.start()-1]) else '')+result
    return re.sub(r'(?<![A-Za-z0-9.])(-?\d{1,6}(?:\.\d{1,4})?)\s*(kg|mg|ml|mL|g|L|°\s*C|℃)(?=$|[가-힣\s,.;:!?()])',replace,text)


def _voice_model_path() -> Path:
    directory_value = os.getenv("LOCAL_TTS_MODEL_DIR", "models/tts")
    directory = Path(directory_value)
    if not directory.is_absolute():
        directory = PROJECT_ROOT / directory
    voice_name = os.getenv("LOCAL_TTS_VOICE", "ko_KR-kss-medium").strip() or "ko_KR-kss-medium"
    return directory / f"{voice_name}.onnx"


def _load_voice():
    global _voice, _voice_path
    path = _voice_model_path()
    if _voice is not None and _voice_path == path:
        return _voice

    with _voice_lock:
        if _voice is not None and _voice_path == path:
            return _voice
        if not path.is_file() or not path.with_suffix(path.suffix + ".json").is_file():
            raise ServiceError("로컬 Piper 한국어 음성 모델이 준비되지 않았습니다. 모델 준비 스크립트를 실행해 주세요.")
        try:
            from piper import PiperVoice

            _voice = PiperVoice.load(str(path))
            _voice_path = path
            return _voice
        except ImportError as exc:
            raise ServiceError("로컬 Piper 의존성이 설치되지 않았습니다. requirements.txt를 설치해 주세요.") from exc
        except Exception as exc:
            raise ServiceError("로컬 Piper 음성 모델을 불러오지 못했습니다. 모델 파일을 확인해 주세요.") from exc


def synthesize_speech(text: str) -> str:
    text = text.strip()
    if not text:
        raise ServiceError("음성으로 만들 답변이 없습니다.")
    try:
        voice = _load_voice()
        OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
        filename = f"reply-{uuid.uuid4().hex[:12]}.wav"
        with wave.open(str(OUTPUT_DIR / filename), "wb") as wav_file:
            voice.synthesize_wav(cooking_speech_text(text), wav_file)
        return filename
    except ServiceError:
        raise
    except Exception as exc:
        raise ServiceError("로컬 Piper 음성을 생성하지 못했습니다. 짧은 답변으로 다시 시도해 주세요.") from exc


def synthesize_speech_bytes(text: str) -> bytes:
    if not isinstance(text,str) or not 0<len(text.strip())<=500:
        raise ServiceError('음성 안내 길이를 확인해 주세요.')
    buffer=BytesIO()
    try:
        with wave.open(buffer,'wb') as wav_file:
            _load_voice().synthesize_wav(cooking_speech_text(text.strip()),wav_file)
        return buffer.getvalue()
    except Exception:
        raise ServiceError('로컬 음성 안내를 생성하지 못했습니다.') from None
    finally: buffer.close()
