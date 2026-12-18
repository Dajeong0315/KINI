"""Single-use ranking history, held only by a short-lived authenticated worker."""
from dataclasses import dataclass
from datetime import date
from time import monotonic

from .lg_kini_repository import obj, weekly_memory
from .meal_reporting import kst_today


LIFETIME = 45


@dataclass
class PreparedHistory:
    account: str
    members: tuple
    today: date
    release: dict
    recipe_ids: list
    memory: dict
    expires: float
    digest: str = ''

    def validation_query(self):
        # Physical versions also change on corrections made outside the app.
        # The membership of the sets matters, including withdrawals and deletions.
        marks = ','.join('?' for _ in self.members)
        selected = (self.account, *self.members)
        params = (*selected, *selected, str(self.today), *selected)
        sources = [
            f'kini_private.members WHERE account_id=? AND id IN ({marks})',
            f'kini_private.meals WHERE account_id=? AND member_id IN ({marks}) AND meal_date BETWEEN DATE \'0001-01-01\' AND ?',
            f'kini_private.ai_preference_analysis WHERE account_id=? AND member_id IN ({marks})',
        ]
        if self.recipe_ids:
            sources.append('public.recipes WHERE release_id=? AND id=ANY(?)')
            params += (self.release['release_id'], self.recipe_ids)
        rows = ' UNION ALL '.join(
            "SELECT tableoid::oid::text || ':' || ctid::text || ':' || xmin::text AS v FROM " + source
            for source in sources)
        sql = """SELECT encode(sha256(convert_to(COALESCE(string_agg(v, ',' ORDER BY v), ''), 'UTF8')),
                        'hex') AS digest FROM (""" + rows + ') versions'
        return sql, params

    def matches(self, cursor, release):
        return (monotonic() < self.expires and release == self.release
                and cursor.fetchone()['digest'] == self.digest)


def prepared_history(repo, ids, today):
    prepared = getattr(repo, 'prepared_history', None)
    if (prepared and monotonic() < prepared.expires and repo.account_id == prepared.account
            and tuple(sorted(ids)) == prepared.members and today == prepared.today):
        return prepared
    return None


def prepare_history(repo, ids):
    """Runs in a read-only repeatable-read transaction, never calls the ranker."""
    today = kst_today()
    people = repo.members(ids)
    release = repo.release()
    if not release or not repo.db.execute(
            "SELECT to_regclass('kini_private.ai_preference_analysis') AS name").fetchone()['name']:
        return None
    meals = repo.meals('0001-01-01', str(today), ids)
    refs = sorted({item['recipe_id'] for meal in meals for item in meal['items']
                   if isinstance(item, dict) and isinstance(item.get('recipe_id'), str)
                   and not obj(item.get('recipe_ref')).get('id')})
    memory = weekly_memory(repo, people, today=today, meals=meals)
    # Retain aggregated ranking inputs only. Never hold meal rows, profiles or feedback.
    scores = {key: memory[key] for key in ('directions', 'recent_recipe_counts', 'preference_scores')}
    prepared = PreparedHistory(repo.account_id, tuple(sorted(ids)), today, release, refs,
                               scores, monotonic() + LIFETIME)
    prepared.digest = repo.db.execute(*prepared.validation_query()).fetchone()['digest']
    return prepared
