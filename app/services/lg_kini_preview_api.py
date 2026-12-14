"""Explicit adapter for the UUID-based LG_KINI tables."""

from contextlib import contextmanager
from datetime import timedelta
from functools import wraps
import os
import time
from uuid import UUID

from flask import Blueprint, current_app, g, jsonify, request
from itsdangerous import BadData, URLSafeTimedSerializer
from pydantic import ValidationError
from werkzeug.security import check_password_hash

from . import meal_reporting as reporting
from .family_api import Credentials, MemberInput, MemberUpdate, NutritionPreview
from .local_identity import _DUMMY_HASH
from .nutrition_targets import profile_goals


api = Blueprint("lg_kini", __name__)
SESSION_COOKIE = "kini_lg_household"
SESSION_TTL = 3600
PROFILE_KEYS = ("height_cm", "weight_kg", "activity_level", "reference_sex")


class ScopeError(ValueError):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


@contextmanager
def database():
    from modules.vision.db.storage_sql import short_inventory, short_fridge
    if short_inventory() or short_fridge():
        raise ScopeError('단축 재고 ID는 lg_kini_v2 앱에서만 사용할 수 있어요.', 503)
    import psycopg
    from psycopg.rows import dict_row

    try:
        with psycopg.connect(
            os.environ["KINI_DATABASE_URL"],
            row_factory=dict_row,
            connect_timeout=5,
        ) as db:
            db.execute("SET LOCAL search_path = kini_private, pg_catalog")
            db.execute("SET LOCAL statement_timeout = '8s'")
            db.execute("SET LOCAL lock_timeout = '4s'")
            yield db
    except psycopg.errors.UniqueViolation as error:
        raise ScopeError("이미 같은 기록이 있어요. 최신 목록을 확인해 주세요.", 409) from error
    except psycopg.IntegrityError as error:
        raise ScopeError("저장할 값과 연결된 기록을 확인해 주세요.", 409) from error
    except psycopg.Error as error:
        current_app.logger.warning("LG_KINI database request failed (%s)", error.sqlstate or type(error).__name__)
        raise ScopeError("LG_KINI에 연결하거나 데이터를 조회할 수 없어요.", 503) from error


def uuid_value(value):
    try:
        from .private_ids import private_id
        return private_id(value)
    except (ValueError, TypeError, AttributeError) as error:
        raise ScopeError("요청한 기록의 ID를 확인해 주세요.") from error


def payload(model):
    try:
        return model.model_validate(request.get_json(silent=True))
    except ValidationError as error:
        raise ScopeError("입력 항목을 확인해 주세요.") from error


def set_scope(db, key, value):
    db.execute("SELECT set_config(%s,%s,true)", (key, value))


def signer():
    return URLSafeTimedSerializer(current_app.secret_key, salt="kini-lg-household-v1")


def account_for_token(db, token):
    try:
        identity = signer().loads(token, max_age=SESSION_TTL)
        account_id = uuid_value(identity["id"])
        expires_at = int(identity["expires_at"])
        if expires_at <= time.time():
            raise ValueError
    except (BadData, KeyError, TypeError, ValueError) as error:
        raise ScopeError("LG_KINI 가구 계정으로 다시 로그인해 주세요.", 401) from error
    set_scope(db, "kini.account_id", account_id)
    row = db.execute(
        "SELECT id, household_name, auth_version FROM accounts WHERE id=%s AND active",
        (account_id,),
    ).fetchone()
    if not row or row["auth_version"] != identity.get("version"):
        raise ScopeError("로그인 세션이 만료됐어요.", 401)
    return row, expires_at


def session_required(view):
    @wraps(view)
    def authorized(*args, **kwargs):
        scheme, _, token = request.headers.get("Authorization", "").partition(" ")
        if scheme.lower() != "bearer" or not token:
            raise ScopeError("로그인이 필요해요.", 401)
        with database() as db:
            g.db = db
            g.account, _ = account_for_token(db, token)
            return view(*args, **kwargs)

    return authorized


def assert_account(account_id):
    if uuid_value(account_id) != str(g.account["id"]):
        raise ScopeError("해당 가구를 조회할 권한이 없어요.", 403)


def session_response(token, account, expires_at):
    response = jsonify(
        access_token=token, token_type="Bearer", expires_at=expires_at,
        household_id=str(account["id"]), role="owner",
    )
    response.set_cookie(
        SESSION_COOKIE, token, max_age=max(0, int(expires_at - time.time())),
        httponly=True, secure=request.is_secure, samesite="Strict", path="/api/auth",
    )
    return response


@api.get("/health/ready")
def ready():
    with database() as db:
        # Check schema and grants without reading any account or record.
        db.execute("SELECT id FROM accounts LIMIT 0")
        db.execute("SELECT id FROM members LIMIT 0")
        db.execute("SELECT id FROM fridges LIMIT 0")
        db.execute("SELECT id FROM inventory_items LIMIT 0")
        db.execute("SELECT id FROM public.recipes LIMIT 0")
        db.execute("SELECT id FROM meals LIMIT 0")
    return jsonify(status="ready", database="LG_KINI")


@api.post("/api/auth/login")
def login():
    obj = payload(Credentials)
    login_name = obj.login_name.lower()
    with database() as db:
        set_scope(db, "kini.login_name", login_name)
        account = db.execute(
            "SELECT id, password_hash, auth_version FROM accounts WHERE lower(login_name)=%s AND active",
            (login_name,),
        ).fetchone()
        password_hash = account["password_hash"] if account else _DUMMY_HASH
        if not check_password_hash(password_hash, obj.password) or not account:
            raise ScopeError("로그인 ID 또는 비밀번호를 확인해 주세요.", 401)
    expires_at = int(time.time()) + SESSION_TTL
    token = signer().dumps({"id": str(account["id"]), "version": account["auth_version"], "expires_at": expires_at})
    return session_response(token, account, expires_at)


@api.get("/api/auth/session")
def restore_session():
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        raise ScopeError("로그인이 필요해요.", 401)
    with database() as db:
        account, expires_at = account_for_token(db, token)
    return session_response(token, account, expires_at)


@api.post("/api/auth/logout")
def logout():
    if not request.is_json:
        raise ScopeError("요청 형식을 확인해 주세요.")
    response = jsonify(status="signed_out")
    response.delete_cookie(SESSION_COOKIE, path="/api/auth", httponly=True, secure=request.is_secure, samesite="Strict")
    return response


def member_view(row):
    if os.getenv('KINI_PRIVATE_STORAGE_VERSION') == 'compact_v1':
        from .lg_kini_repository import profile
        person=profile(row)
        return {**person,**profile_goals(person)}
    stored = {"fiber_g" if key == "dietary_fiber_g" else key: value
              for key, value in row["nutrition_targets"].items()}
    member = {
        "id": str(row["id"]), "name": row["name"], "age": row["age"],
        **{field: row["profile"].get(field) for field in PROFILE_KEYS},
        "allergies": row["allergies"], "allergy_status": row["allergy_status"],
        "preferences": row["preferences"].get("food", []),
        "constraints": row["preferences"].get("health_constraints", []),
    }
    return {**member, **profile_goals({
        **member,
        "targets": {key: value["amount"] for key, value in stored.items()},
        "target_sources": {key: value.get("source_type", value.get("source", "configured"))
                           for key, value in stored.items()},
    })}


def member_rows():
    return g.db.execute(
        """SELECT id,name,age,profile,allergies,allergy_status,preferences,nutrition_targets
           FROM members WHERE account_id=%s ORDER BY created_at,id""",
        (g.account["id"],),
    ).fetchall()


@api.get("/api/households/<account_id>")
@session_required
def household(account_id):
    assert_account(account_id)
    return jsonify(
        id=account_id, name=g.account["household_name"], role="owner",
        activity_level_supported=True, nutrition_profile_supported=True,
        members=[member_view(row) for row in member_rows()],
    )


@api.post("/api/households/<account_id>/nutrition-targets/preview")
@session_required
def preview_nutrition_targets(account_id):
    assert_account(account_id)
    return jsonify(profile_goals(payload(NutritionPreview).model_dump()))


def adjust_member(model, original=None):
    values = model.model_dump(exclude_unset=original is not None)
    profile = dict(original["profile"]) if original else {}
    preferences = dict(original["preferences"]) if original else {}
    allergies = original["allergies"] if original else []
    status = original["allergy_status"] if original else "unknown"
    for key in PROFILE_KEYS:
        if key in values:
            profile[key] = values[key]
    if "dislikes" in values:
        other_preferences = [entry for entry in preferences.get("food", []) if entry.get("kind") != "dislike"]
        preferences["food"] = other_preferences + [
            {"kind": "dislike", "value": value} for value in dict.fromkeys(values["dislikes"])
        ]
    if "allergies" in values:
        allergies = list(dict.fromkeys(values["allergies"]))
        status = "declared" if allergies else "none" if status == "none" else "unknown"
    name = values.get("name", original["name"] if original else None)
    age = values.get("age", original["age"] if original else None)
    if name is None or age is None or not values:
        raise ScopeError("가족 이름과 나이를 확인해 주세요.")
    return name, age, profile, preferences, allergies, status


@api.post("/api/households/<account_id>/members")
@session_required
def create_member(account_id):
    from psycopg.types.json import Jsonb

    assert_account(account_id)
    name, age, profile, preferences, allergies, status = adjust_member(payload(MemberInput))
    row = g.db.execute(
        """INSERT INTO members(account_id,name,age,profile,preferences,allergies,allergy_status)
           VALUES (%s,%s,%s,%s,%s,%s,%s)
           RETURNING id,name,age,profile,preferences,allergies,allergy_status,nutrition_targets""",
        (account_id, name, age, Jsonb(profile), Jsonb(preferences), Jsonb(allergies), status),
    ).fetchone()
    return jsonify(member_view(row)), 201


@api.patch("/api/households/<account_id>/members/<member_id>")
@session_required
def edit_member(account_id, member_id):
    from psycopg.types.json import Jsonb

    assert_account(account_id)
    member_id = uuid_value(member_id)
    original = g.db.execute(
        """SELECT name,age,profile,preferences,allergies,allergy_status FROM members
           WHERE account_id=%s AND id=%s FOR NO KEY UPDATE""",
        (account_id, member_id),
    ).fetchone()
    if not original:
        raise ScopeError("가족 구성원을 찾을 수 없어요.", 404)
    name, age, profile, preferences, allergies, status = adjust_member(payload(MemberUpdate), original)
    row = g.db.execute(
        """UPDATE members SET name=%s,age=%s,profile=%s,preferences=%s,allergies=%s,allergy_status=%s
           WHERE account_id=%s AND id=%s
           RETURNING id,name,age,profile,preferences,allergies,allergy_status,nutrition_targets""",
        (name, age, Jsonb(profile), Jsonb(preferences), Jsonb(allergies), status, account_id, member_id),
    ).fetchone()
    return jsonify(member_view(row))


@api.get("/api/data/status")
@session_required
def data_status():
    return jsonify(dataset_mode="lg_kini", meal_feedback_enabled=False)


@api.get("/api/data-releases")
@session_required
def releases():
    current = g.db.execute(
        "SELECT release_id FROM sources.active_data_releases WHERE source_code='mfds_nutrition'"
    ).fetchone()
    return jsonify(current={"nutrition_release_id": str(current["release_id"]) if current else None})


@api.get("/api/data-quality/summary")
@session_required
def data_quality():
    foods = g.db.execute("SELECT count(*) AS total FROM public.foods").fetchone()
    mappings = g.db.execute(
        "SELECT count(*) AS total FROM public.recipe_ingredients WHERE ingredient_id IS NOT NULL"
    ).fetchone()
    return jsonify(official_food_items=foods["total"], active_mappings=mappings["total"])


def report_scope():
    household_id = request.args.get("household_id")
    if household_id is not None:
        assert_account(household_id)
    member_id = request.args.get("member_id")
    family = member_rows()
    if member_id is not None:
        member_id = uuid_value(member_id)
        family = [row for row in family if str(row["id"]) == member_id]
        if not family:
            raise ScopeError("가구 구성원을 확인해 주세요.", 403)
    period = request.args.get("period", "week")
    if period not in {"today", "week"}:
        raise ScopeError("조회 기간을 확인해 주세요.")
    last_day = reporting.kst_today()
    first_day = last_day - timedelta(days=6 if period == "week" else 0)
    return family, member_id, period, first_day, last_day


def meal_view(row):
    member = {"member_id": str(row["member_id"]), "member_name": row["member_name"]}
    items = []
    for item in row["items"]:
        nutrition = {
            nutrient: item["nutrition"].get(nutrient, {}).get("amount")
            if item["nutrition"].get(nutrient, {}).get("status") == "calculated" else None
            for nutrient in reporting.NUTRIENTS
        }
        items.append({
            **member, "servings": item["quantity"] if item["quantity_type"] == "servings" else None,
            "nutrition": nutrition, "data_quality": "recorded" if all(v is not None for v in nutrition.values()) else "incomplete",
        })
    return {
        "record_id": str(row["id"]), "recipe_name": ", ".join(item["name"] for item in row["items"]),
        "meal_date": row["meal_date"].isoformat(), "meal_type": row["meal_slot"],
        "eaten_at": row["confirmed_at"].isoformat(),
        "participants": [{**member, "id": member["member_id"], "name": member["member_name"]}],
        "items": items, "nutrition_totals": reporting._nutrition(items),
        "data_quality": "recorded" if all(item["data_quality"] == "recorded" for item in items) else "incomplete",
    }


MEAL_ROWS = """SELECT e.id,e.member_id,e.meal_date,e.meal_slot,e.items,e.confirmed_at,m.name AS member_name
               FROM meals e JOIN members m ON m.account_id=e.account_id AND m.id=e.member_id"""


def meal_rows(member_id, first_day, last_day):
    return g.db.execute(
        MEAL_ROWS + """ WHERE e.account_id=%s AND e.status='confirmed' AND e.meal_date BETWEEN %s AND %s
              AND (%s::text IS NULL OR e.member_id=%s) ORDER BY e.confirmed_at DESC,e.id DESC""",
        (g.account["id"], first_day, last_day, member_id, member_id),
    ).fetchall()


def query_integer(name, default, minimum, maximum):
    try:
        value = int(request.args.get(name, default))
    except (ValueError, TypeError) as error:
        raise ScopeError("조회 범위를 확인해 주세요.") from error
    if not minimum <= value <= maximum:
        raise ScopeError("조회 범위를 확인해 주세요.")
    return value


def common_report(member_id, period, first_day, last_day):
    return {
        "household_id": str(g.account["id"]), "member_id": member_id, "period": period,
        "start_date": first_day.isoformat(), "end_date": last_day.isoformat(),
        "timezone": "Asia/Seoul", "units": reporting.UNITS,
    }


@api.get("/api/meal-records")
@session_required
def recent_meals():
    from .lg_kini_preview_external_meals import external_records

    _, member_id, period, first_day, last_day = report_scope()
    limit = query_integer("limit", 20, 1, 100)
    offset = query_integer("offset", 0, 0, 1000000)
    records = [meal_view(row) for row in meal_rows(member_id, first_day, last_day)]
    records.extend(external_records(first_day, last_day, member_id=member_id))
    records.sort(key=lambda item: (reporting.eaten_time(item["eaten_at"]), item["record_id"]), reverse=True)
    return jsonify(
        **common_report(member_id, period, first_day, last_day), offset=offset, limit=limit,
        records=records[offset:offset + limit], has_more=offset + limit < len(records),
    )


@api.get("/api/meal-records/<record_id>")
@session_required
def meal_detail(record_id):
    from .lg_kini_preview_external_meals import external_records

    if request.args.get("household_id"):
        assert_account(request.args["household_id"])
    record_id = uuid_value(record_id)
    row = g.db.execute(
        MEAL_ROWS + " WHERE e.account_id=%s AND e.id=%s AND e.status='confirmed'",
        (g.account["id"], record_id),
    ).fetchone()
    record = meal_view(row) if row else next(iter(external_records(record_id=record_id)), None)
    if not record:
        raise ScopeError("식사 기록을 찾을 수 없어요.", 404)
    return jsonify({**record, "household_id": str(g.account["id"]), "units": reporting.UNITS})


@api.route("/api/meal-records/<string:record_id>/feedback", methods=["GET", "POST"])
@session_required
def meal_feedback(record_id):
    from .lg_kini_repository import Repository
    from .postgres_repository import PostgresConnection

    if request.args.get("household_id"):
        assert_account(request.args["household_id"])
    data = None
    if request.method == "POST":
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            raise ScopeError("평가 항목을 확인해 주세요.")
        if "household_id" in data:
            assert_account(data["household_id"])
    repo = Repository(PostgresConnection(g.db), g.account["id"])
    try:
        feedback = repo.meal_feedback(record_id, data)
    except (ValueError, TypeError, AttributeError) as error:
        raise ScopeError("평가 항목과 대상 구성원을 확인해 주세요.") from error
    except PermissionError as error:
        raise ScopeError("평가 대상 구성원을 확인해 주세요.", 403) from error
    if feedback is None:
        raise ScopeError("평가할 조리 식사 기록을 찾을 수 없어요.", 404)
    if request.method == "GET":
        return jsonify(feedback=feedback or None)
    return jsonify(status="saved", feedback=feedback)


@api.get("/api/reports/nutrition")
@session_required
def nutrition_report():
    from .lg_kini_catalog_meals import measured_records
    from .lg_kini_reporting import recorded_comparison
    from .lg_kini_preview_external_meals import external_records

    family, member_id, period, first_day, last_day = report_scope()
    records = [meal_view(row) for row in meal_rows(member_id, first_day, last_day)]
    outside = external_records(first_day, last_day, member_id=member_id)
    summary = report_summary(records, measured_records(outside, member_id))
    profiles = []
    for person in family:
        person = member_view(person)
        personal = [row for row in records if row["participants"][0]["id"] == person["id"]]
        personal_outside = measured_records(outside, person["id"])
        profiles.append({
            "member_id": person["id"], "member_name": person["name"],
            **report_summary(personal, personal_outside),
            **{key: person[key] for key in ("targets", "target_sources", "target_ranges")},
            **recorded_comparison(personal, outside, person["id"], person),
        })
    daily = []
    for offset in range((last_day - first_day).days + 1):
        day = (first_day + timedelta(days=offset)).isoformat()
        daily.append({"date": day, **report_summary(
            [row for row in records if row["meal_date"] == day],
            measured_records([row for row in outside if row["meal_date"] == day], member_id),
        )})
    return jsonify(
        **common_report(member_id, period, first_day, last_day), **summary,
        daily=daily, members=profiles, excluded_invalid_timestamp_count=0,
        recorded_regular_meal_count=sum(reporting._has_servings(row) for row in records),
    )


def report_summary(regular, outside):
    from .lg_kini_catalog_meals import recorded_totals

    summary = reporting._summary(regular + outside)
    summary["external_nutrition_count"] = len(outside)
    if outside:
        totals = recorded_totals([item for record in regular + outside for item in record["items"]])
        summary["nutrition_totals"] = totals
        summary["known_nutrition_totals"] = totals
        summary["total_servings"] = reporting._sum(item["servings"] for record in regular for item in record["items"])
    return summary
