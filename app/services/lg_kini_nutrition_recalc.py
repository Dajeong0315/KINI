"""Conservative completion of eligible historical snapshots; no guessed facts.

Only the existing original-recommendation fallback is allowed. Other pending
sources stay pending until a reviewed source/basis mapping is available.
"""
from .meal_storage import items_json
import json

from .lg_kini_cooking import lock_account
from .lg_kini_cooking_review import legacy_recipe_estimate


def recalculate(repo, start, end, *, apply=False):
    if start > end or (end-start).days > 366:
        raise ValueError('재계산 범위는 최대 367일입니다.')
    changed = 0
    with repo.db:
        if apply:
            lock_account(repo)
        rows = repo.meals(str(start), str(end))
        for row in rows:
            if row['status'] != 'confirmed':
                continue
            items = [legacy_recipe_estimate(repo, item) for item in row['items']]
            if items == row['items']:
                continue
            changed += 1
            if apply:
                result = repo.db.execute('''UPDATE kini_private.meals
                    SET items=?::jsonb,revision=revision+1,updated_at=CURRENT_TIMESTAMP
                    WHERE account_id=? AND id=? AND revision=? AND status='confirmed' ''',
                    (items_json(items), repo.account_id, row['id'], row['revision']))
                if result.rowcount != 1:
                    raise ValueError('식사 기록이 변경되어 재계산을 중단했습니다.')
    return {'candidate_records':changed, 'applied':apply, 'source_policy':'original_recommendation_only',
            'aggregation':'nutrition_api_and_weekly_memory_read_current_snapshots'}
