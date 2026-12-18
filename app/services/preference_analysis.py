"""Member-scoped materialized weekly preferences; no AI calls or request writes.

The snapshot expires at the next KST weekly boundary, not 30 days after a meal.
Its confidence label is descriptive and never changes the existing +/-2 score.
"""
from collections import defaultdict
from datetime import date, datetime, time, timedelta, timezone
import hashlib
import json
import math
import re

from .weekly_preferences import POLICY_VERSION, week_bounds

KST = timezone(timedelta(hours=9))
ANALYZER = POLICY_VERSION + ':member-snapshot-v2'
MESSAGE_EVIDENCE_ID = re.compile(r'CM[0-9]{6}|[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}')

CONVERSATION_TERMS = {
    '브로콜리': ('ingredient', '브로콜리', 'prefer'),
    '새우': ('ingredient', '새우', 'prefer'),
    '버섯 싫': ('ingredient', '버섯', 'avoid'),
    '피망 싫': ('ingredient', '피망', 'avoid'),
}


def conversation_facts(repo, member_id, *, start, end):
    """Read explicit member utterances without making an AI call.

    Conversation retention is optional on older deployments, so absence of the
    table/column is treated as no facts. Only user messages with canonical or
    legacy UUID identifiers are eligible as materialized evidence.
    """
    if not getattr(repo.db, 'is_postgres', False):
        return []
    try:
        exists = repo.db.execute("SELECT to_regclass('kini_private.conversation_messages') AS relation").fetchone()
        if not exists or exists['relation'] is None:
            return []
        rows = repo.db.execute('''SELECT m.id,m.content,m.created_at
            FROM kini_private.conversation_messages m
            JOIN kini_private.conversation_sessions s
              ON s.account_id=m.account_id AND s.id=m.session_id
            WHERE m.account_id=? AND s.speaker_member_id=? AND m.role='user'
              AND m.created_at>=? AND m.created_at<?
            ORDER BY m.created_at,m.id''',
            (repo.account_id, member_id, start.isoformat(), end.isoformat())).fetchall()
    except Exception:
        return []
    facts = []
    for row in rows:
        source_id = str(row['id'])
        if not MESSAGE_EVIDENCE_ID.fullmatch(source_id):
            continue
        content = str(row['content'] or '')
        for term, (feature_type, value, signal) in CONVERSATION_TERMS.items():
            if term in content:
                facts.append({'source_id': source_id, 'feature_type': feature_type,
                              'value': value, 'signal': signal,
                              'observed_at': str(row['created_at'])})
    return facts


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), default=str)


def processing_granted(consents):
    entries = [c for c in consents if isinstance(c, dict) and c.get('purpose') == 'ai_processing']
    if not entries:
        return False
    try:
        ordered = [(datetime.fromisoformat(c['decided_at'].replace('Z', '+00:00')), c) for c in entries]
        if any(at.utcoffset() is None for at, _ in ordered):
            return False
        # At the same instant a withdrawal wins; text ordering cannot compare offsets.
        return max(ordered, key=lambda pair: (pair[0], pair[1].get('decision') != 'granted'))[1].get('decision') == 'granted'
    except (KeyError, TypeError, ValueError, AttributeError):
        return False


def _object(value, kind=dict):
    if isinstance(value, str):
        value = json.loads(value)
    return value if isinstance(value, kind) else kind()


def _positive(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value > 0


def source_facts(account_id, member_id, meals, references, *, today):
    """Keep recipe identity release-bound and retain one current rating per meal."""
    from .lg_kini_repository import recipe_key
    facts = defaultdict(list)
    for meal in meals:
        if meal.get('account_id') != account_id or meal.get('member_id') != member_id:
            raise PermissionError('분석 원본의 가구·구성원을 확인해 주세요.')
        day = date.fromisoformat(str(meal['meal_date']))
        if day > today or meal['status'] != 'confirmed':
            continue
        items = _object(meal.get('items'), list)
        for item in items:
            if not isinstance(item, dict) or not _positive(item.get('quantity')):
                continue
            ref = _object(item.get('recipe_ref')) or references.get(item.get('recipe_id'), {})
            if not isinstance(ref.get('id'), str):
                continue
            taste = _object(item.get('feedback')).get('taste')
            feedback = _object(meal.get('feedback'))
            if 'taste' in feedback:
                taste = feedback['taste'] if len(items) == 1 else None
            facts[recipe_key(ref)].append({
                'recipe_id': ref['id'], 'meal_id': meal['id'], 'date': day.isoformat(),
                'slot': meal['meal_slot'], 'taste': taste,
                'observed_at': str(meal.get('confirmed_at') or meal.get('created_at') or ''),
            })
    return dict(facts)


def build_snapshot(account_id, person, meals, references, consents, *, today, now=None, conversations=()):
    """Compute from authoritative inputs, with no probability/retired thresholds."""
    if not isinstance(today, date):
        today = date.fromisoformat(today)
    now = now or datetime.now(timezone.utc)
    previous, last, monday = week_bounds(today)
    expiry = datetime.combine(monday + timedelta(days=7), time(), KST).isoformat()
    facts = source_facts(account_id, person['id'], meals, references, today=today)
    sources = [{k: m.get(k) for k in ('id', 'account_id', 'member_id', 'meal_date',
               'meal_slot', 'status', 'revision', 'items', 'feedback', 'confirmed_at', 'created_at')}
               for m in sorted(meals, key=lambda m: m['id'])]
    digest = hashlib.sha256(canonical({
        'account_id': account_id, 'member_id': person['id'], 'policy': ANALYZER,
        'week': str(monday), 'preferences': person.get('preferences', []),
        'preference_observed_at': person.get('preference_observed_at'),
        'consents': consents, 'sources': sources,
        'conversations': conversations,
        'references': {k: references[k] for k in sorted(references)
                       if any(i.get('recipe_id') == k for m in meals for i in _object(m.get('items'), list)
                              if isinstance(i, dict))},
    }).encode('utf-8')).hexdigest()
    signals = []
    long_term_signals = []
    # Profile likes/dislikes are direct, member-owned declarations. Keep their
    # provenance distinct from meal inference and from spoken conversation.
    try:
        profile_at = datetime.fromisoformat(str(person.get('preference_observed_at')).replace('Z', '+00:00'))
        if profile_at.tzinfo is None or profile_at > now:
            profile_at = None
    except (TypeError, ValueError):
        profile_at = None
    if profile_at is not None:
        declared = defaultdict(set)
        for preference in person.get('preferences', []):
            if isinstance(preference, dict) and preference.get('kind') in ('like', 'dislike'):
                value = preference.get('value')
                if isinstance(value, str):
                    declared[value.strip()].add(preference['kind'])
        seen = set()
        for preference in person.get('preferences', []):
            if not isinstance(preference, dict) or preference.get('kind') not in ('like', 'dislike'):
                continue
            value = preference.get('value')
            if not isinstance(value, str) or not value.strip() or len(value.strip()) > 100:
                continue
            key = value.strip()
            if key in seen or len(declared[key]) != 1:
                continue
            seen.add(key)
            long_term_signals.append({
                'feature_type': 'ingredient', 'value': key,
                'signal': 'prefer' if preference['kind'] == 'like' else 'avoid',
                'confidence': 'high', 'support_count': 1, 'contradiction_count': 0,
                'context': {}, 'last_observed_at': profile_at.isoformat(),
                'expires_at': (profile_at + timedelta(days=90)).isoformat(),
                'evidence_refs': [{'source_type': 'member_profile', 'source_id': person['id']}],
            })
    for key, entries in sorted(facts.items()):
        current = max(entries, key=lambda e: (e['date'], e['slot'], e['meal_id']))
        direction = {'good': 'prefer', 'bad': 'avoid'}.get(current['taste'])
        weeks = [[e for e in entries if start <= date.fromisoformat(e['date']) < end]
                 for start, end in ((previous, last), (last, monday))]
        recurring = all(weeks)
        # Direct evidence and recurrence are two alternative bases, never two bonuses.
        if direction:
            basis, evidence = 'meal_taste', [current]
        elif recurring:
            basis = 'weekly_repeat'
            evidence = [max(w, key=lambda e: (e['date'], e['slot'], e['meal_id'])) for w in weeks]
            direction = 'prefer'
        else:
            continue
        # Meal IDs, not item counts or shared household votes, identify independent facts.
        evidence = list({e['meal_id']: e for e in evidence}.values())
        observed = max(evidence, key=lambda e: (e['date'], e['slot'], e['meal_id']))['observed_at']
        try:
            at = datetime.fromisoformat(observed.replace('Z', '+00:00'))
            if at.utcoffset() is None or at >= datetime.fromisoformat(expiry):
                continue
        except (TypeError, ValueError):
            continue
        signals.append({
            'feature_type': 'menu', 'value': current['recipe_id'], 'signal': direction,
            'confidence': 'low', 'support_count': len(evidence), 'contradiction_count': 0,
            'context': {'situation': basis}, 'last_observed_at': at.isoformat(),
            'expires_at': expiry,
            'evidence_refs': [{'source_type': 'meal_feedback' if basis == 'meal_taste' else 'meal_consumption',
                               'source_id': e['meal_id']} for e in evidence],
        })
    for fact in conversations:
        try:
            at = datetime.fromisoformat(str(fact['observed_at']).replace('Z', '+00:00'))
        except (TypeError, ValueError):
            continue
        if at.tzinfo is None or at >= now or at.date() > today:
            continue
        long_term_signals.append({
            'feature_type': fact['feature_type'], 'value': fact['value'],
            'signal': fact['signal'], 'confidence': 'medium', 'support_count': 1,
            'contradiction_count': 0, 'context': {},
            'last_observed_at': at.isoformat(),
            'expires_at': (at + timedelta(days=90)).isoformat(),
            'evidence_refs': [{'source_type': 'conversation_message',
                               'source_id': fact['source_id']}],
        })
    if len(signals) + len(long_term_signals) > 50:
        raise ValueError('취향 근거가 저장 한도를 넘어 검토가 필요합니다.')
    return {'analysis': {'schema_version': 'member-preference-v1', 'analyzer_version': ANALYZER,
                         'analyzed_at': now.isoformat(), 'long_term': long_term_signals, 'contextual': signals},
            'source_hash': digest, 'facts': facts, 'week_start': str(monday)}


def analysis_rows(repo, member_ids):
    """Legacy fixtures may not contain the opt-in materialized table."""
    if not member_ids or not getattr(repo.db, 'is_postgres', False):
        return None
    exists = repo.db.execute("SELECT to_regclass('kini_private.ai_preference_analysis') AS relation").fetchone()
    if not exists or exists['relation'] is None:
        return None
    marks = ','.join('?' for _ in member_ids)
    return {row['member_id']: dict(row) for row in repo.db.execute(f'''
        SELECT a.*,m.consents,m.updated_at AS preference_observed_at FROM kini_private.ai_preference_analysis a
        JOIN kini_private.members m ON m.account_id=a.account_id AND m.id=a.member_id
        WHERE a.account_id=? AND a.member_id IN ({marks})''', (repo.account_id, *member_ids))}


def verified_snapshot(row, expected, *, now):
    if not row.get('learning_enabled') or row.get('status') != 'ready':
        return None
    consents = _object(row.get('consents'), list)
    if not processing_granted(consents) or row.get('source_hash') != expected['source_hash']:
        return None
    analysis = _object(row.get('analysis'))
    # A hash is provenance, not permission to accept arbitrary edited signals.
    stable = lambda a: {k: v for k, v in a.items() if k != 'analyzed_at'}
    if stable(analysis) != stable(expected['analysis']):
        return None
    try:
        if any(datetime.fromisoformat(s['expires_at']) <= now
               for group in ('contextual', 'long_term') for s in analysis[group]):
            return None
    except (KeyError, TypeError, ValueError):
        return None
    return analysis


def cached_current_ratings(repo, people, meals, references, current_ratings, weekly_meals, *, today):
    """Replace validated current facts; never add persisted points to live points.

    Pending/stale snapshots use authoritative live facts. Disabled/withdrawn
    member snapshots cannot supply learned ratings. Direct profile fields remain.
    """
    rows = analysis_rows(repo, [p['id'] for p in people])
    if rows is None:
        return current_ratings
    result = dict(current_ratings)
    for person in people:
        mid = person['id']
        row = rows.get(mid)
        consents = _object(row.get('consents'), list) if row else []
        if row is None or not row['learning_enabled'] or not processing_granted(consents):
            result = {k: v for k, v in result.items() if k[0] != mid}
            for k in [k for k in weekly_meals if k[0] == mid]:
                del weekly_meals[k]
            continue
        personal = [m for m in meals if m['member_id'] == mid]
        try:
            expected = build_snapshot(repo.account_id,
                                      {**person, 'preference_observed_at': row.get('preference_observed_at')},
                                      personal, references, consents, today=today)
        except ValueError:
            # A materialization limit must not make safe live calculation unavailable.
            continue
        analysis = verified_snapshot(row, expected, now=datetime.combine(today, time(), KST))
        if analysis is None:
            continue
        signals = {ref['source_id']: s for s in analysis['contextual']
                   if s['context']['situation'] == 'meal_taste' for ref in s['evidence_refs']}
        for (member_id, key), (order, value) in list(result.items()):
            if member_id != mid:
                continue
            entries = expected['facts'].get(key, [])
            if not entries:
                continue
            signal = signals.get(order[2])
            if signal:
                result[(mid, key)] = (order, 1 if signal['signal'] == 'prefer' else -1)
        repeat_signals = [s for s in analysis['contextual']
                          if s['context']['situation'] == 'weekly_repeat']
        previous, last, monday = week_bounds(today)
        for (member_id, key), weeks in list(weekly_meals.items()):
            if member_id != mid:
                continue
            entries = expected['facts'].get(key, [])
            if not entries:
                continue
            entry_ids = {e['meal_id'] for e in entries}
            signal = next((s for s in repeat_signals if s['value'] == entries[0]['recipe_id']
                           and {r['source_id'] for r in s['evidence_refs']} <= entry_ids), None)
            if signal:
                refs = {r['source_id'] for r in signal['evidence_refs']}
                weekly_meals[(mid, key)] = {
                    index: {e['meal_id'] for e in entries if e['meal_id'] in refs
                            and start <= date.fromisoformat(e['date']) < end}
                    for index, (start, end) in enumerate(((previous, last), (last, monday)))}
    return result


def refresh_member(repo, person, *, today, apply=False):
    """Explicit operator write, CAS-protected; identical source data is a no-op."""
    from .lg_kini_recommendations import reference
    rows = analysis_rows(repo, [person['id']]) or {}
    row = rows.get(person['id'])
    if not row or not row['learning_enabled'] or not processing_granted(_object(row.get('consents'), list)):
        raise PermissionError('구성원의 학습 활성화·AI 처리 동의를 확인해 주세요.')
    meals = repo.meals('0001-01-01', str(today), [person['id']])
    ids = sorted({i['recipe_id'] for m in meals for i in m['items']
                  if isinstance(i, dict) and isinstance(i.get('recipe_id'), str)})
    references = {r['id']: reference(r) for r in repo.recipes(ids=ids)} if ids else {}
    conversations = conversation_facts(repo, person['id'],
                                       start=datetime.combine(date(2026, 11, 16), time()),
                                       end=datetime.combine(today + timedelta(days=1), time()))
    expected = build_snapshot(repo.account_id,
                              {**person, 'preference_observed_at': row.get('preference_observed_at')},
                              meals, references,
                              _object(row.get('consents'), list), today=today,
                              conversations=conversations)
    analysis = expected['analysis']
    if not repo.db.execute('SELECT kini_private.member_ai_preference_valid(?::jsonb) AS valid',
                           (canonical(analysis),)).fetchone()['valid']:
        raise ValueError('분석 JSON 검증에 실패했습니다.')
    unchanged = row['status'] == 'ready' and verified_snapshot(
        row, expected, now=datetime.combine(today, time(), KST)) is not None
    changed = False
    if apply and not unchanged:
        updated = repo.db.execute('''UPDATE kini_private.ai_preference_analysis
            SET analysis=?::jsonb,status='ready',source_hash=?,revision=revision+1
            WHERE account_id=? AND member_id=? AND revision=? AND learning_enabled
            AND EXISTS (SELECT 1 FROM kini_private.members m WHERE m.account_id=? AND m.id=?
                        AND m.consents=?::jsonb)
            RETURNING revision''', (canonical(analysis), expected['source_hash'], repo.account_id,
                                   person['id'], row['revision'], repo.account_id, person['id'],
                                   canonical(_object(row.get('consents'), list)))).fetchone()
        if updated is None:
            raise RuntimeError('분석 원본 또는 동의 상태가 변경됐습니다. 다시 확인해 주세요.')
        changed = True
    return {'member_id': person['id'], 'analysis': analysis, 'source_hash': expected['source_hash'],
            'changed': changed, 'unchanged': unchanged, 'source_meals': len(meals)}
