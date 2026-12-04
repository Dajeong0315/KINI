"""Read current meal facts once; no append-only learning projection or AI calls."""
import os
import math
from collections import defaultdict
from datetime import timedelta
from .meal_reporting import eaten_time

POLICY_VERSION = 'meal-feedback-v1'
TASTE_POINTS = {'taste_satisfied': 2., 'taste_neutral': 0., 'taste_dissatisfied': -2.}
GUIDANCE = {
    'seasoning_bland': '이 메뉴가 싱겁다는 평가가 있었습니다. 식이·나트륨 제한 안에서 간을 직접 확인하세요.',
    'seasoning_balanced': '이 메뉴의 간이 적당하다는 평가가 있었습니다. 실제 재료와 양념을 다시 확인하세요.',
    'seasoning_salty': '이 메뉴가 짜다는 평가가 있었습니다. 양념을 넣기 전에 간과 나트륨 제한을 확인하세요.',
    'difficulty_easy': '이 메뉴가 쉬웠다는 평가가 있었습니다. 이번에도 조리 순서를 확인하세요.',
    'difficulty_moderate': '이 메뉴의 난이도가 적당하다는 평가가 있었습니다. 순서대로 진행하세요.',
    'difficulty_hard': '이 메뉴가 어렵다는 평가가 있었습니다. 조리 순서를 먼저 읽고 재료를 준비하세요.',
}


def current_facts(db, household_id, participant_ids):
    if os.getenv('KINI_B_MEAL_FEEDBACK_ENABLED', '0') != '1':
        return []
    placeholders = ','.join('?' for _ in participant_ids)
    if not placeholders:
        return []
    # The meal evaluation is shared by its participants, not attributed as an
    # individual taste preference to the first respondent or every ingredient.
    return [dict(row) for row in db.execute(f'''SELECT f.*,r.recipe_id
        FROM meal_feedback f JOIN meal_records r ON r.id=f.record_id
        JOIN meal_sessions s ON s.id=r.session_id
        WHERE s.household_id=? AND f.status='submitted'
        AND EXISTS (SELECT 1 FROM meal_session_participants p WHERE p.session_id=s.id
            AND p.member_id IN ({placeholders}))
        ORDER BY r.id DESC''', (household_id, *participant_ids))]


def recipe_effect(facts, recipe_id):
    # Average of at most five current meal evaluations. Repeated edits/retries
    # never add samples. Bounded ±2 points within the existing ±15 preference cap.
    rows = [row for row in facts if row['recipe_id'] == recipe_id][:5]
    tastes = [TASTE_POINTS[row['taste']] for row in rows if row['taste'] in TASTE_POINTS]
    points = round(sum(tastes) / len(tastes), 4) if tastes else 0.
    advice = []
    for dimension in ('seasoning', 'difficulty'):
        row = next((row for row in rows if row[dimension] in GUIDANCE), None)
        if row:
            advice.append(dict(dimension=dimension, code=row[dimension], record_id=row['record_id'],
                               revision=row['revision'], message=GUIDANCE[row[dimension]]))
    evidence = [dict(record_id=row['record_id'], revision=row['revision'], taste=row['taste'])
                for row in rows if row['taste'] in TASTE_POINTS]
    return points, evidence, advice


def evaluation_learning(db, household_id, participant_ids, today, dismissed=()):
    """Recompute shared recipe preference from current explicit meal ratings.

    Read-only account rows plus feature-gated shared rows: no evidence/profile is
    written. A meal is one independent source regardless of retries, revision
    count, or the number of participants. Only actual eaters can carry it into
    their shared recommendation; the respondent is not a personal attribution.
    """
    if not participant_ids:
        return [], []
    marks = ','.join('?' for _ in participant_ids)
    scope = f'''JOIN meal_records r ON r.id=f.record_id JOIN meal_sessions s ON s.id=r.session_id
        WHERE s.household_id=? AND substr(r.eaten_at,1,10)>=? AND substr(r.eaten_at,1,10)<=?
        AND EXISTS (SELECT 1 FROM meal_record_items i JOIN members m ON m.id=i.member_id
            WHERE i.record_id=r.id AND i.member_id IN ({marks})
            AND m.household_id=s.household_id AND i.servings>0)'''
    params = (household_id,(today-timedelta(days=90)).isoformat(),(today+timedelta(days=1)).isoformat(),*participant_ids)
    # The current screen writes account-scoped choices. Multiple respondents
    # still contribute ONE meal, and conflicting/neutral ratings are not a
    # directional preference. Account identity is never a family member ID.
    accounts = defaultdict(list)
    for raw in db.execute('''SELECT f.record_id,f.taste,r.recipe_id,r.eaten_at
            FROM meal_account_feedback f '''+scope,params):
        accounts[raw['record_id']].append(dict(raw))
    rows=[]
    codes={'good':'taste_satisfied','bad':'taste_dissatisfied','okay':'taste_neutral'}
    for values in accounts.values():
        tastes={codes.get(r['taste'],'taste_neutral') for r in values}
        rows.append({**values[0],'revision':0,'taste':next(iter(tastes)) if len(tastes)==1 else 'taste_neutral'})
    if os.getenv('KINI_B_MEAL_FEEDBACK_ENABLED','0')=='1':
        # A current meal-scoped evaluation (including skipped) supersedes old
        # account rows so a skip cannot resurrect older positive evidence.
        shared=[dict(r) for r in db.execute('''SELECT f.record_id,f.revision,f.taste,f.status,r.recipe_id,r.eaten_at
            FROM meal_feedback f '''+scope,params)]
        overrides={r['record_id'] for r in shared}
        rows=[r for r in rows if r['record_id'] not in overrides]
        rows.extend({**r,'taste':r['taste'] if r['status']=='submitted' else None} for r in shared)
    # Even an adapter accidentally returning multiple revisions cannot increase
    # the weight of a source. Edits retain the original meal date for decay.
    current = {}
    for raw in rows:
        row = dict(raw)
        previous = current.get(row['record_id'])
        if previous is None or row['revision'] > previous['revision']:
            current[row['record_id']] = row
    suppressed = {str(r['feature_value']) for r in dismissed if r['feature_type']=='recipe'}
    grouped = defaultdict(list)
    for row in current.values():
        if row['taste'] not in {'taste_satisfied','taste_dissatisfied'}:
            continue
        at = eaten_time(row['eaten_at'])
        age = (today-at.date()).days if at else None
        if age is not None and 0 <= age < 90 and str(row['recipe_id']) not in suppressed:
            grouped[row['recipe_id']].append((row, at.date(), age))
    learned, observations = [], []
    for recipe_id, entries in sorted(grouped.items()):
        days = len({day for _,day,_ in entries})
        positive = math.fsum(2**(-age/28) for row,_,age in entries if row['taste']=='taste_satisfied')
        negative = math.fsum(2**(-age/28) for row,_,age in entries if row['taste']=='taste_dissatisfied')
        total = positive+negative
        agreement = max(positive,negative)/total
        confidence = total/(total+3)*agreement
        active = len(entries)>=5 and days>=3 and agreement>=.8 and confidence>=.6
        observations.append({'recipe_id':recipe_id, 'evidence_count':len(entries),
            'distinct_days':days, 'confidence':round(confidence,4),
            'status':'active' if active else 'observing', 'scope':'shared_meal'})
        if active:
            learned.append({'member_id':None,'feature_type':'recipe','feature_value':str(recipe_id),
                'inference':'prefer' if positive>=negative else 'avoid','confidence':confidence,
                'evidence_count':len(entries),'status':'active','scope':'shared_meal',
                'policy':'meal-taste-draft-v1'})
    return learned, observations
