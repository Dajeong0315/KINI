"""Optional, private KINI speech endpoint and B-side client. No DB or cloud SDK."""
from __future__ import annotations

from io import BytesIO
import hmac
import json
import os
import re
import threading
from urllib.parse import urlsplit

from flask import Flask, Request, jsonify, request
import requests

from . import local_stt
from .errors import ServiceError

PATH = "/v1/audio/transcriptions"
LIMIT = 2 * 1024 * 1024
SLOTS = 2
FORMATS = {"audio/webm": "webm", "audio/mp4": "m4a", "audio/ogg": "ogg",
           "audio/wav": "wav", "audio/x-wav": "wav", "audio/mpeg": "mp3"}


def _token():
    token = os.getenv("KINI_GPU_STT_TOKEN", "")
    if not re.fullmatch(r"[A-Za-z0-9._~-]{32,256}", token):
        raise RuntimeError("Set a dedicated KINI_GPU_STT_TOKEN")
    return token


def configured_endpoint():
    enabled = os.getenv("KINI_GPU_STT_ENABLED", "0")
    if enabled == "0":
        return None
    if enabled != "1":
        raise RuntimeError("Invalid KINI_GPU_STT_ENABLED")
    base = os.getenv("KINI_GPU_STT_BASE_URL", "").rstrip("/")
    url = urlsplit(base)
    if (not url.hostname or url.username is not None or url.password is not None
            or url.path or url.query or url.fragment or "\\" in base
            or not (url.scheme == "https" or
                    (url.scheme == "http" and url.hostname == "127.0.0.1" and url.port))):
        raise RuntimeError("Use the private HTTPS speech origin or a loopback tunnel")
    _token()
    return base + PATH


def transcribe(endpoint, data, mime, timeout):
    """Invoked only after B authorizes the account and recommendation."""
    if mime not in FORMATS or not 0 < len(data) <= LIMIT:
        raise ValueError("invalid audio")
    if timeout <= 0:
        raise TimeoutError()
    try:
        with requests.Session() as client:
            client.trust_env = False
            with client.post(
                endpoint, headers={"Authorization": "Bearer " + _token()},
                data={"model": os.getenv("KINI_GPU_STT_MODEL", "small"), "language": "ko",
                      "response_format": "json"},
                files={"file": ("speech." + FORMATS[mime], data, mime)},
                timeout=(min(2, timeout / 3), min(10, timeout * 2 / 3)),
                allow_redirects=False, stream=True,
            ) as response:
                if response.status_code != 200:
                    raise ServiceError("GPU 음성 인식에 실패했습니다.")
                raw = response.raw.read(8193, decode_content=True)
                if len(raw) > 8192:
                    raise ValueError("invalid response size")
                text = json.loads(raw)["text"]
                if not isinstance(text, str) or not text.strip() or len(text) > 1000:
                    raise ValueError("invalid transcript")
                return local_stt._checked_transcript(text.strip())
    except requests.Timeout:
        raise TimeoutError() from None


class _MemoryRequest(Request):
    def _get_file_stream(self, *args, **kwargs):
        # Werkzeug normally spools larger multipart uploads to disk.
        return BytesIO()


def create_app():
    """Run on the private GPU host with one process and two inference slots."""
    token = _token()
    model_name, device, _, _ = local_stt._settings()
    if device != "cuda":
        raise RuntimeError("Set LOCAL_STT_DEVICE=cuda on the GPU server")
    model = local_stt._load_model(workers=SLOTS)
    slots = threading.BoundedSemaphore(SLOTS)
    app = Flask(__name__, static_folder=None)
    app.request_class = _MemoryRequest
    app.config["MAX_CONTENT_LENGTH"] = LIMIT + 16384

    @app.after_request
    def no_cache(response):
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.get("/health/ready")
    def ready():
        return jsonify(status="ready", device=model.model.device, model=model_name,
                       compute_type=model.model.compute_type)

    @app.post(PATH)
    def recognize():
        auth = request.headers.get("Authorization", "")
        if not hmac.compare_digest(auth.encode(), ("Bearer " + token).encode()):
            return jsonify(error="unauthorized"), 401
        if not slots.acquire(blocking=False):
            return jsonify(error="busy"), 503
        try:
            if (request.mimetype != "multipart/form-data" or len(request.files.getlist("file")) != 1
                    or request.form.get("language") != "ko" or request.form.get("model") != model_name
                    or request.form.get("response_format", "json") != "json"):
                return jsonify(error="invalid_request"), 400
            audio = request.files["file"]
            if audio.mimetype not in FORMATS:
                return jsonify(error="unsupported_audio"), 415
            data = audio.read(LIMIT + 1)
            if not 0 < len(data) <= LIMIT:
                return jsonify(error="invalid_size"), 413
            try:
                text = local_stt.transcribe_audio_bytes(data, model=model)
            except ServiceError:
                return jsonify(error="transcription_failed"), 422
            if not 0 < len(text) <= 1000:
                return jsonify(error="invalid_transcript"), 422
            return jsonify(text=text)
        finally:
            slots.release()

    return app
