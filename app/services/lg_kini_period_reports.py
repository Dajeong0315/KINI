"""Read-only report source using the authenticated runtime connection."""
from datetime import date

from .lg_kini_ids import entity_id
from .lg_kini_repository import obj
from .lg_kini_cooking_review import legacy_recipe_estimate, preload_legacy_estimates


class ReportSource:
    def __init__(self, repo):
        self.repo = repo
        self.external_available = None

    def _scope(self, account):
        if entity_id(account) != self.repo.account_id:
            raise PermissionError('다른 가구입니다.')

    def members(self, account, member_id=None):
        self._scope(account)
        clause = ' AND id=?' if member_id else ''
        query = 'SELECT * FROM kini_private.members WHERE account_id=?' + clause + ' ORDER BY id'
        args = (self.repo.account_id, entity_id(member_id)) if member_id else (self.repo.account_id,)
        if hasattr(self.repo.db, 'read_batch'):
            # These reads are independent and remain scoped to this report request.
            members, availability = self.repo.db.read_batch([
                (query, args),
                ("SELECT to_regclass('kini_private.external_meals') IS NOT NULL "
                 "AND to_regclass('kini_private.external_meal_members') IS NOT NULL AS available", ()),
            ])
            rows = list(members)
            self.external_available = availability.fetchone()['available']
        else:
            rows = list(self.repo.db.execute(query, args))
        if member_id and not rows:
            raise PermissionError('선택한 구성원의 접근 권한이 없습니다.')
        return [{**dict(r), 'id': entity_id(r['id']),
                 **{key: obj(r[key], list if key == 'allergies' else dict)
                    for key in ('profile','preferences','nutrition_targets','allergies')}} for r in rows
                if member_id is None or entity_id(r['id']) == entity_id(member_id)]

    def meals(self, account, start, end, member_ids):
        self._scope(account)
        # Reuse the same historical nutrition completion as the nutrition view.
        rows = list(self.repo.meals(str(start), str(end), member_ids))
        preload_legacy_estimates(self.repo, rows)
        meals = [{**row, 'member_id': entity_id(row['member_id']),
                 'meal_date': date.fromisoformat(str(row['meal_date'])),
                 'feedback': obj(row['feedback']),
                 'items': [legacy_recipe_estimate(self.repo, i) for i in obj(row['items'], list)]}
                for row in rows]
        from .lg_kini_catalog_meals import external_records
        for record in external_records(self.repo.db,self.repo.account_id,start,end, available=self.external_available):
            for item in record['items']:
                if item['member_id'] not in member_ids:
                    continue
                facts={key:{'status':'pending','amount':None,
                       **({'estimate':{'amount':value}} if value is not None else {})}
                       for key,value in item['nutrition'].items()}
                meals.append({'id':'external:'+record['record_id'], 'member_id':item['member_id'],
                    'meal_date':date.fromisoformat(record['meal_date']), 'meal_slot':record.get('meal_slot'),
                    'status':'confirmed','updated_at':record['eaten_at'],'catalog_external':True,
                    'items':[{'name':record['recipe_name'],'nutrition':facts}]})
        return meals

    @staticmethod
    def supplement_analysis(analysis, meals, policy):
        from modules.report.report_data import NUTRIENTS,item_value
        member=analysis['member']['id'];period=analysis['period']
        extra=[m for m in meals if m.get('catalog_external') and not m.get('meal_slot')
               and m['member_id']==member and period['start']<=str(m['meal_date'])<=period['end']]
        if not extra:return
        totals={}
        for key in NUTRIENTS:
            values=[item_value(item,key,policy)[0] for meal in extra for item in meal['items']]
            totals[key]=sum(values) if values and all(v is not None for v in values) else None
        analysis['unassigned_external']={'record_count':len(extra),'nutrition_totals':totals}
        analysis['notices'].append('끼니 미지정 외식은 별도 합산하며 하루 완전성·부족/과다 판단에는 사용하지 않았어요.')
