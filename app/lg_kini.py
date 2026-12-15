"""Local Flask entry point for the LG_KINI database contract."""

import os
from pathlib import Path

from flask import Flask, jsonify, render_template, request

from .thinq_demo import thinq_demo
from .services.lg_kini_preview_api import ScopeError, api
from .services import (  # Register the routes before the blueprint.
    lg_kini_preview_catalog, lg_kini_preview_external_meals, lg_kini_preview_inventory,
    lg_kini_preview_recommendations,
)


def create_app():
    app = Flask(__name__)
    app.register_blueprint(thinq_demo)
    secret = os.environ.get("KINI_GREENFIELD_SESSION_SECRET", "")
    if len(secret) < 32:
        raise RuntimeError("Set KINI_GREENFIELD_SESSION_SECRET to a private random value.")
    if os.environ.get("KINI_DB_SCHEMA") != "kini_private":
        raise RuntimeError("LG_KINI requires KINI_DB_SCHEMA=kini_private.")
    if not os.environ.get("KINI_DATABASE_URL"):
        raise RuntimeError("Set the LG_KINI PostgreSQL connection URL.")
    app.secret_key = secret
    app.config["MAX_CONTENT_LENGTH"] = 1024 * 1024
    app.config["B_RULES_ONLY"] = True
    app.register_blueprint(api)

    @app.errorhandler(ScopeError)
    def invalid_request(error):
        return jsonify(error=str(error)), error.status

    @app.errorhandler(413)
    def request_too_large(_error):
        return jsonify(error="요청 크기가 너무 큽니다."), 413

    @app.get("/")
    @app.get("/fridge")
    @app.get("/mobile")
    def screen():
        device = request.path.strip("/") or "auto"
        return render_template("index.html", device_mode=device, db_layout="lg_kini",
                               demo_allow_unverified_composition=os.getenv('KINI_DEMO_ALLOW_UNVERIFIED_COMPOSITION') == '1')

    @app.after_request
    def protect_private_response(response):
        if request.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    return app


if __name__ == "__main__":
    from dotenv import dotenv_values, load_dotenv

    root = Path(__file__).resolve().parents[1]
    load_dotenv(root / ".env.supabase.local", interpolate=False)
    photo_settings = dotenv_values(root / ".env", interpolate=False, encoding="utf-8-sig")
    for setting in ("OPENAI_API_KEY", "OPENAI_MEAL_VISION_MODEL"):
        if not os.environ.get(setting) and photo_settings.get(setting):
            os.environ[setting] = photo_settings[setting]
    create_app().run(host=os.getenv("APP_HOST", "127.0.0.1"), port=int(os.getenv("APP_PORT", "5002")))
