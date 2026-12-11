"""Read-only rules recommendations for the LG_KINI local preview."""

from flask import g, jsonify

from .lg_kini_api import RecommendationListInput
from .lg_kini_preview_api import ScopeError, api, assert_account, payload, session_required
from .lg_kini_preview_inventory import inventory_rows
from .lg_kini_recommendations import ALLERGY_STATUS_UNKNOWN_REASON, recommend
from .lg_kini_repository import Repository, number
from .postgres_repository import PostgresConnection


class PreviewRepository(Repository):
    def release(self, source=None):
        if source is None:
            from .lg_kini_repository import recipe_source
            source = recipe_source()
        if source == '10000recipe':
            return super().release(source)
        active = self.db.execute(
            """SELECT release_id,cache_version FROM sources.active_data_releases
               WHERE source_code=? AND release_status='published'""", (source,),
        ).fetchone()
        if active is None:
            return None
        return {"release_id": str(active["release_id"]), "version": str(active["cache_version"]), "source": source}

    def inventory(self, *, ingredient_catalog=None):
        rows = inventory_rows()
        for row in rows:
            row["quantity"] = number(row["quantity"])
            if row["received_at"]:
                row["received_at"] = row["received_at"].isoformat()
        return rows


@api.post("/api/recommendations")
@session_required
def recommendations():
    form = payload(RecommendationListInput)
    conditions = form.model_dump(mode="json", exclude={"result_limit"})
    assert_account(conditions["household_id"])
    if conditions["excluded_recipe_ids"]:
        raise ScopeError("공개 레시피 ID를 사용해 주세요.")

    repo = PreviewRepository(PostgresConnection(g.db), g.account["id"])
    try:
        result = recommend(repo, conditions, only_recipe_id=conditions["inventory_recipe_external_id"],
                           include_allergy_review=True, result_limit=form.result_limit)
    except PermissionError as error:
        raise ScopeError("이 가구의 식사 대상을 선택해 주세요.", 403) from error

    candidates = result["recommendations"]
    review = result.get("allergy_review_candidates", [])
    excluded = result["excluded"]
    allergy_excluded_count = sum(bool(row.get("allergen_conflicts")) for row in excluded)
    release = repo.release()
    message = None
    if (candidates or review) and (release is None or any(
        row["recipe_ref"]["release_id"] != release["release_id"] or row["recipe_ref"]["version"] != release["version"]
        for row in candidates + review
    )):
        candidates, review = [], []
        result["status"] = "stale_unvalidated"
        message = "레시피 정보가 갱신됐어요. 다시 요청해 주세요."
    elif release is None:
        message = "현재 공개된 식약처 레시피가 없어요."
    elif review:
        message = "알레르기 충돌 메뉴는 대체 검토용이에요. 원본으로 조리할 수 없어요."
    elif not candidates:
        if excluded and all(ALLERGY_STATUS_UNKNOWN_REASON in row["reasons"] for row in excluded):
            message = "선택한 가족의 알레르기 확인이 필요해요."
        elif allergy_excluded_count:
            message = "알레르기 재료가 확인된 메뉴를 제외한 뒤 현재 조건에 맞는 후보가 없어요."
        else:
            message = "현재 조리 시간과 재료 조건을 충족하는 메뉴를 찾지 못했어요."

    return jsonify(status=result["status"], recommendations=candidates, message=message,
                   allergy_review_candidates=review, allergy_excluded_count=allergy_excluded_count,
                   participant_ids=result["participant_ids"], ranking_source=result["ranking_source"],
                   explanation="가족 조건, 조리 시간, 재고를 확인하고 메뉴 순위를 매겼어요." if candidates else None,
                   excluded=sorted(excluded, key=lambda row: not row.get("allergen_conflicts"))[:8],
                   data_quality=result["data_quality"], warnings=result["warnings"],
                   requires_confirmation=result["requires_confirmation"])
