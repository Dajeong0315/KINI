"""Read-only report source using the authenticated runtime connection."""
from datetime import date

from .lg_kini_repository import obj, uid
from .lg_kini_cooking_review import legacy_recipe_estimate


class ReportSource:
    def __init__(self, repo):
        self.repo = repo

    def _scope(self, account):
        if uid(account) != self.repo.account_id:
            raise PermissionError('다른 가구입니다.')

    def members(self, account, member_id=None):
        self._scope(account)
        if member_id:
            self.repo.members([member_id])
        rows = self.repo.db.execute('SELECT * FROM kini_private.members WHERE account_id=? ORDER BY id',
                                    (self.repo.account_id,))
        return [{**dict(r), 'id': uid(r['id']),
                 **{key: obj(r[key], list if key == 'allergies' else dict)
                    for key in ('profile','preferences','nutrition_targets','allergies')}} for r in rows
                if member_id is None or uid(r['id']) == uid(member_id)]

    def meals(self, account, start, end, member_ids):
        self._scope(account)
        # Reuse the same historical nutrition completion as the nutrition view.
        rows = self.repo.meals(str(start), str(end), member_ids)
        return [{**row, 'member_id': uid(row['member_id']),
                 'meal_date': date.fromisoformat(str(row['meal_date'])),
                 'feedback': obj(row['feedback']),
                 'items': [legacy_recipe_estimate(self.repo, i) for i in obj(row['items'], list)]}
                for row in rows]
