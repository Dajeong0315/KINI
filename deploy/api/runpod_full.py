"""Private RunPod candidate for the full B service. No installer or cutover."""
from __future__ import annotations

import argparse
from decimal import Decimal
import os
from pathlib import Path
import stat
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
PORT = 5111
BASE = f"http://127.0.0.1:{PORT}"
GPU_PREWARM_SECONDS = 180


def require(ok, reason):
    if not ok:
        raise SystemExit("STOP " + reason)


def configure(path):
    from dotenv import dotenv_values

    path = path.resolve(strict=True)
    require(path.is_file() and not path.is_relative_to(ROOT), "use a protected env file outside the release")
    if os.name == "posix":
        require(stat.S_IMODE(path.stat().st_mode) == 0o600 and path.stat().st_uid == os.geteuid(),
                "check env ownership and mode 0600")
    def parse(file):
        return dotenv_values(file, encoding="utf-8-sig", interpolate=False)
    example = parse(ROOT / "deploy/api/runpod.env.example")
    values = parse(path)
    require(not (values.keys() - example.keys()), "unexpected environment options")
    for name, default in example.items():
        require(bool(values.get(name)), "missing " + name)
        if name == "KINI_B_DEADLINE_SECONDS":
            require(values[name] in {"60", "90"}, "recommendation deadline")
        elif default and name not in {"LOCAL_STT_MODEL_DIR", "LOCAL_TTS_MODEL_DIR"}:
            require(values[name] == default, "profile mismatch " + name)
    require(len(values["KINI_SESSION_SECRET"]) >= 32, "session secret")
    require(values["KINI_B_EXTERNAL_APPROVED"] == "1", "external service approval")
    for name in ["KINI_DEMO_ALLOW_UNVERIFIED_COMPOSITION", "KINI_VOICE_TEXT_STORAGE", "KINI_VOICE_RETENTION_READY"]:
        require(values[name] in {"0", "1"}, name)
    require(values["KINI_VOICE_TEXT_STORAGE"] == "0" or values["KINI_VOICE_RETENTION_READY"] == "1",
            "retention job not confirmed")
    state = Path(values["KINI_RUNPOD_STATE_DIR"])
    require(state.is_absolute() and state.is_dir() and not state.resolve().is_relative_to(ROOT)
            and os.access(state, os.W_OK) and (os.name != "posix" or not state.stat().st_mode & 0o077),
            "check private state directory")
    for provider, prefix in (("OPENAI", "KINI_OPENAI_TEST"), ("TAVILY", "KINI_TAVILY")):
        mode = values["KINI_" + provider + "_BUDGET_MODE"]
        require(mode in {"limited", "unlimited"}, "budget mode")
        if mode == "limited":
            usd = Decimal(values[prefix + "_MAX_USD"])
            calls = int(values[prefix + "_MAX_CALLS"])
            require(0 < calls <= 300 and usd.is_finite() and usd > 0, "budget limits")
            if provider == "TAVILY":
                require(calls <= 5 and usd <= Decimal("0.04"), "Tavily limits")
        values["KINI_" + provider + "_BUDGET_FILE"] = str(state / (provider.lower() + ".sqlite3"))
    values["KINI_PUBLIC_EVIDENCE_CACHE_FILE"] = str(state / "preparation.sqlite3")
    values["KINI_MEAL_FEEDBACK_OPTIONS_FILE"] = str(ROOT / "deploy/api/meal-feedback-options.v1.json")
    # Do not inherit demo DB paths, alternate AI endpoints, or tracing settings.
    for key in list(os.environ):
        if key.startswith(("KINI_", "OPENAI_", "SUPABASE_", "TAVILY_", "OLLAMA_", "LOCAL_STT_", "LOCAL_TTS_",
                           "LANGCHAIN_", "LANGSMITH_")):
            del os.environ[key]
    os.environ.update(values)
    os.environ.update(HF_HUB_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1")


def voice_check():
    import numpy as np
    from app.services import local_stt, local_tts

    import ctranslate2
    require(ctranslate2.get_cuda_device_count() > 0, "CUDA device missing")
    model = local_stt._load_model()
    require(model.model.device == "cuda" and model.model.compute_type == "float16", "Whisper CUDA FP16")
    segments, _ = model.transcribe(np.zeros(16000, dtype=np.float32), language="ko",
                                   beam_size=1, max_new_tokens=4, vad_filter=False)
    list(segments)  # Exercise lazy encoder and decoder kernels before accepting audio.
    require(local_tts.synthesize_speech_bytes("키니 음성 확인").startswith(b"RIFF"), "Piper synthesis")
    print("OK Whisper CUDA FP16 inference and Piper WAV")


def ollama_check(client):
    from app.b_runtime import inspect_readiness, prime_inspector_at_startup

    # CUDA kernel preparation can exceed the regular readiness window after
    # a cold container start. Warm the real synthetic privacy frame before
    # checking the ordinary readiness contract and accepting user traffic.
    inspect_readiness(timeout=GPU_PREWARM_SECONDS)
    prime_inspector_at_startup()
    model = os.environ["OLLAMA_MODEL"]
    warm = client.post("http://127.0.0.1:11434/api/generate",
                       json={"model": model, "stream": False, "keep_alive": -1},
                       timeout=(2, GPU_PREWARM_SECONDS), allow_redirects=False)
    require(warm.status_code == 200 and warm.json().get("done") is True, "cooking model")
    for port in (11434, 11435):
        response = client.get(f"http://127.0.0.1:{port}/api/ps", timeout=4, allow_redirects=False)
        require(response.status_code == 200 and any(
            row.get("name") in (model, model + ":latest") and row.get("size_vram", 0) > 0
            for row in response.json()["models"]), f"Ollama GPU {port}")
    print("OK isolated privacy inspection and both Ollama instances using VRAM")


def verify(client):
    for path in ("/health/live", "/health/ready", "/mobile", "/fridge", "/api/data/inventory"):
        res = client.get(BASE + path, timeout=(2, 35), allow_redirects=False)
        require(res.status_code == (401 if path.startswith("/api/") else 200), path)
        if path.startswith("/health/"):
            data = res.json()
            require(data["storage"] == "postgres" and data["ai_mode"] == "real", "wrong runtime")
            if path.endswith("ready"):
                require(data["status"] == "ready" and data["required_inspector"] == "ollama"
                        and data["external_ai"] == "openai", "wrong readiness")
        elif not path.startswith("/api/"):
            require("KINI_DB_CONTRACT" in res.text and "lg_kini_v2" in res.text, "wrong UI contract")
        print("OK", path, res.status_code)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["check", "start", "verify", "voice"])
    parser.add_argument("--env", type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    os.chdir(ROOT)
    sys.path.insert(0, str(ROOT))
    import requests
    if args.action == "voice":
        os.environ.update(LOCAL_STT_DEVICE="cuda", LOCAL_STT_COMPUTE_TYPE="float16", LOCAL_STT_MODEL="small",
                          HF_HUB_OFFLINE="1")
        voice_check()
        return
    with requests.Session() as client:
        client.trust_env = False
        if args.action == "verify":
            verify(client)
            return
        if args.action == "start":
            require(os.name == "posix" and os.geteuid() != 0, "run as a dedicated non-root account")
            import socket
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", PORT))
        require(args.env, "--env required")
        print("Checking operator settings", flush=True)
        configure(args.env)
        from app.b_runtime import settings
        from scripts.ops.check_server_db import check
        settings()
        print("Checking read-only database gate", flush=True)
        check()
        print("Checking Whisper and Piper", flush=True)
        subprocess.run([sys.executable, __file__, "voice"], check=True, timeout=90)
        print("Checking Ollama", flush=True)
        ollama_check(client)
    if args.action == "start":
        os.environ.pop("GUNICORN_CMD_ARGS", None)
        print("Starting private candidate on " + BASE, flush=True)
        os.execv(sys.executable, [sys.executable, "-m", "gunicorn", "--config", "deploy/api/gunicorn.conf.py",
                                  "--bind", f"127.0.0.1:{PORT}", "app.b_runtime:create_app()"])


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        # Never include paths, request bodies, driver exceptions, or connection strings.
        raise SystemExit("STOP " + type(exc).__name__ + " (see last check)") from None
