"""Preview routes for date-based external meals."""

from functools import partial
import os

from flask import g, jsonify, request

from . import lg_kini_catalog_meals as catalog
from .lg_kini_preview_api import ScopeError, api, payload, session_required


def preview_ai():
    key = os.getenv("OPENAI_API_KEY", "").strip()
    model = os.getenv("OPENAI_MEAL_VISION_MODEL", "").strip() or "gpt-4o-mini"
    return partial(catalog.ask_openai, key, model) if key else None


def external_records(*args, **kwargs):
    return catalog.external_records(g.db, g.account["id"], *args, **kwargs)


@api.post("/api/external-meals")
@session_required
def save_external_meal():
    try:
        data, status = catalog.save_external_meal(g.db, g.account["id"], payload(catalog.ExternalMealInput))
    except catalog.CatalogMealError as error:
        raise ScopeError(str(error), error.status) from error
    return jsonify(data), status


@api.post("/api/external-meals/nutrition")
@session_required
def lookup_external_nutrition():
    try:
        result = catalog.lookup_external_nutrition(g.db, payload(catalog.NutritionLookup), preview_ai())
    except catalog.CatalogMealError as error:
        raise ScopeError(str(error), error.status) from error
    return jsonify(result)


@api.post("/api/external-meals/identify")
@session_required
def identify_external_meal():
    try:
        result = catalog.identify_external_meal(
            request.stream.read(catalog.MAX_PHOTO_BYTES + 1), request.mimetype, preview_ai(),
        )
    except catalog.CatalogMealError as error:
        raise ScopeError(str(error), error.status) from error
    return jsonify(result)
