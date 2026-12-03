"""Read-only weekly taste policy. Raw meals and people never enter the AI wire."""
from collections import defaultdict
from datetime import date, timedelta
import math
import os

from .meal_reporting import eaten_time, kst_today
from .recipe_combinations import canonical

POLICY_VERSION = 'weekly-preferences-v1'
# A bounded tie-break on the existing +/-15 personalization scale, not a
# confidence threshold or a probability. Explicit dislikes always veto a bonus.
PREFERENCE_POINTS = 2.0


def week_bounds(today):
    if not isinstance(today, date):
        today = date.fromisoformat(today)
    monday = today - timedelta(days=today.weekday())
    return monday - timedelta(days=14), monday - timedelta(days=7), monday


def load_preferences(db, household_id, people, *, today=None):
    today = today or kst_today()
    if not isinstance(today, date):
        today = date.fromisoformat(today)
    previous, last, monday = week_bounds(today)
    ids = [person['id'] for person in people]
    result = dict(policy_version=POLICY_VERSION, week_start=last.isoformat(),
                  previous_week_start=previous.isoformat(), week_end=(monday-timedelta(days=1)).isoformat(),
                  meals=defaultdict(lambda: defaultdict(set)), recent=defaultdict(set),
                  explicit=[], ratings={})
    if not ids:
        return result
    marks = ','.join('?' for _ in ids)
    # SQL narrows the range with a one-day timezone margin; KST determines the
    # real week. Only confirmed positive intake links establish consumption.
    rows = db.execute(f'''SELECT r.id,r.recipe_id,r.eaten_at,i.member_id,i.servings
        FROM meal_records r JOIN meal_sessions s ON s.id=r.session_id
        JOIN meal_record_items i ON i.record_id=r.id
        JOIN members m ON m.id=i.member_id AND m.household_id=s.household_id
        WHERE s.household_id=? AND i.member_id IN ({marks})
        AND substr(r.eaten_at,1,10)>=? AND substr(r.eaten_at,1,10)<=?''',
        (household_id, *ids, (previous-timedelta(days=1)).isoformat(), (today+timedelta(days=1)).isoformat()))
    for row in rows:
        at = eaten_time(row['eaten_at'])
        amount = row['servings']
        if at is None or row["recipe_id"] is None or amount is None or not math.isfinite(amount) or amount <= 0:
            continue
        day = at.date()
        if previous <= day < monday:
            result['meals'][(row['member_id'], row['recipe_id'])][0 if day < last else 1].add(row['id'])
        if today-timedelta(days=6) <= day <= today:
            result['recent'][row['recipe_id']].add(row['id'])
    # Latest explicit statement wins; there is no five-event/90-day/confidence
    # gate. Selection and cooking events are not explicit taste statements.
    suppressed = {(r['member_id'], r['feature_type'], canonical(r['feature_value']))
        for r in db.execute("SELECT member_id,feature_type,feature_value FROM inferred_preferences WHERE household_id=? AND status='dismissed'", (household_id,))}
    latest = {}
    for raw in db.execute('SELECT * FROM preference_evidence WHERE household_id=? ORDER BY id', (household_id,)):
        row = dict(raw)
        if row['member_id'] is not None and row['member_id'] not in ids:
            continue
        if row['source_type'] not in {'conversation', 'recommendation_feedback'}:
            continue
        if row['source_type'] == 'recommendation_feedback' and row['signal'] != 'avoid':
            continue  # selected/cooked events are not an explicit taste rating
        at = eaten_time(row['observed_at'])
        expiry = eaten_time(row['expires_at']) if row['expires_at'] else None
        key = (row['member_id'], row['feature_type'], canonical(row['feature_value']))
        if (at is None or at.date() > today or key in suppressed or
                (row['expires_at'] and (expiry is None or expiry.date() <= today))):
            continue
        if row['signal'] not in {'prefer', 'avoid', 'neutral'}:
            continue
        order = (at, row['id'])
        if key not in latest or order > latest[key][0]:
            latest[key] = (order, row)
    result['explicit'] = [row for _, row in latest.values()]
    result['ratings'] = _ratings(db, household_id, ids, today)
    return result


def _ratings(db, household_id, ids, today):
    """Current account/shared evaluations; one fact per meal, actual eaters only."""
    marks = ','.join('?' for _ in ids)
    scope = f'''JOIN meal_records r ON r.id=f.record_id
        JOIN meal_sessions s ON s.id=r.session_id WHERE s.household_id=?
        AND EXISTS (SELECT 1 FROM meal_record_items i JOIN members m ON m.id=i.member_id
        WHERE i.record_id=r.id AND i.member_id IN ({marks}) AND i.servings>0
        AND m.household_id=s.household_id)'''
    accounts = defaultdict(list)
    for row in db.execute('SELECT f.record_id,f.taste,r.recipe_id,r.eaten_at FROM meal_account_feedback f JOIN account_households ah ON ah.account_id=f.account_id '+scope+' AND ah.household_id=s.household_id', (household_id, *ids)):
        accounts[row['record_id']].append(dict(row))
    records = {}
    codes = {'good':1, 'bad':-1, 'okay':0}
    for record_id, rows in accounts.items():
        values = {codes.get(row['taste'], 0) for row in rows}
        records[record_id] = (rows[0], values.pop() if len(values) == 1 else 0)
    if os.getenv('KINI_B_MEAL_FEEDBACK_ENABLED', '0') == '1':
        for raw in db.execute('SELECT f.record_id,f.taste,f.status,r.recipe_id,r.eaten_at FROM meal_feedback f '+scope, (household_id, *ids)):
            row = dict(raw)
            signal = {'taste_satisfied':1, 'taste_dissatisfied':-1}.get(row['taste'], 0)
            records[row['record_id']] = (row, signal if row['status'] == 'submitted' else 0)
    # Latest meal's current evaluation is direct evidence. A revision never
    # increases sample counts, and skipped/neutral does not resurrect old taste.
    latest = {}
    for row, signal in records.values():
        at = eaten_time(row['eaten_at'])
        if at is None or at.date() > today:
            continue
        key = row['recipe_id']
        if key not in latest or (at, row['record_id']) > latest[key][0]:
            latest[key] = ((at, row['record_id']), signal)
    return {key:value for key, (_, value) in latest.items()}


def score_preferences(state, people, recipe_id, names):
    names = {canonical(name) for name in names}
    features = {('ingredient', name) for name in names} | {('recipe', str(recipe_id))}
    applied, ignored = [], []
    points = 0.0
    veto_repeat = False
    relevant = [r for r in state['explicit'] if (r['feature_type'], canonical(r['feature_value'])) in features]
    for row in relevant:
        personal = row['member_id'] is not None
        if not personal and any(r['member_id'] is not None and r['feature_type'] == row['feature_type']
                and canonical(r['feature_value']) == canonical(row['feature_value']) for r in relevant):
            ignored.append(dict(member_id=None, feature_value=row['feature_value'], ignored_reason='개인 선호 우선'))
            continue
        signal = dict(member_id=row['member_id'], feature_type=row['feature_type'],
                      feature_value=row['feature_value'], inference=row['signal'], evidence_count=1)
        direct = {pref['kind'] for person in people if row['member_id'] in (None, person['id'])
            for pref in person.get('preferences', []) if canonical(pref.get('value', '')) == canonical(row['feature_value'])}
        if (row['signal'] == 'prefer' and 'dislike' in direct) or (row['signal'] == 'avoid' and 'like' in direct):
            ignored.append({**signal, 'ignored_reason':'명시 비선호 우선' if 'dislike' in direct else '명시 선호 우선'})
            continue
        adjustment = PREFERENCE_POINTS * {'prefer':1, 'avoid':-1, 'neutral':0}[row['signal']]
        points += adjustment
        veto_repeat |= adjustment < 0
        applied.append({**signal, 'adjustment':adjustment})
    profile_dislikes = any(pref.get('kind') == 'dislike' and canonical(pref.get('value', '')) in names
        for person in people for pref in person.get('preferences', []))
    rating = state['ratings'].get(recipe_id, 0)
    if recipe_id in state['ratings']:
        adjustment = PREFERENCE_POINTS * rating
        # A registered dislike cannot be turned into an inferred positive.
        if adjustment > 0 and (profile_dislikes or veto_repeat):
            adjustment = 0.0
        points += adjustment
        applied.append(dict(feature_type='recipe', feature_value=str(recipe_id),
                            inference='meal_taste', adjustment=adjustment))
    repeated = [(member_id, weeks) for (member_id, rid), weeks in state['meals'].items()
        if rid == recipe_id and weeks[0] and weeks[1]]
    recurring = bool(repeated) and not (profile_dislikes or veto_repeat or rating < 0)
    if recurring:
        bonus = 0.0 if rating > 0 else PREFERENCE_POINTS
        points += bonus
        applied.append(dict(feature_type='recipe', feature_value=str(recipe_id),
            inference='weekly_repeat', consecutive_weeks=2, adjustment=bonus))
    return round(max(-15, min(15, points)), 4), applied, ignored, recurring
