"""Tenant-scoped adapter for the existing reminder state machine.

Uses operation_logs metadata only. The accompanying RLS candidate must be
reviewed separately; importing this module never installs permissions.
"""
from dataclasses import asdict
from datetime import date, datetime, time
import json
import os

from modules.meal_record.meal_reminders import (
    MealKey, ReminderState, ReminderStoreError, KST, evaluate_household,
    list_active, to_kst,
)
from .lg_kini_ids import entity_id
from .private_ids import new_resource_id
from .lg_kini_repository import obj


def configuration():
    """No implicit product-policy decisions or activation."""
    draft = os.getenv('KINI_REMINDER_DRAFT_POLICY', 'hold')
    after = os.getenv('KINI_REMINDER_AFTER_HOURS', 'hide')
    if (os.getenv('KINI_MEAL_REMINDERS_ENABLED') != '1'
            or draft not in ('hold', 'unrecorded', 'recorded')
            or after not in ('hide', 'show')
            or os.getenv('KINI_REMINDER_PRESENTATION', 'individual') != 'individual'):
        return None
    return {'draft': draft, 'after_hours': after}


class ReminderStore:
    def __init__(self, repo, *, draft_policy):
        if draft_policy not in ('hold', 'unrecorded', 'recorded'):
            raise ValueError('draft policy required')
        self.repo, self.db, self.draft = repo, repo.db, draft_policy

    def _scope(self, household):
        if entity_id(household) != self.repo.account_id:
            raise PermissionError('다른 가구입니다.')

    def _query(self, sql, args):
        try:
            return self.db.execute(sql, args)
        except Exception:
            # The state machine deliberately holds on storage failures. Do not
            # expose driver diagnostics, account identifiers, or DSNs.
            raise ReminderStoreError('reminder_storage_unavailable') from None

    def members(self, household):
        self._scope(household)
        return [entity_id(r['id']) for r in self._query(
            'SELECT id FROM kini_private.members WHERE account_id=?', (self.repo.account_id,))]

    def meal_times(self, household, member):
        self._scope(household)
        if os.getenv('KINI_PRIVATE_STORAGE_VERSION') in {'compact_v1', 'compact_v2'}:
            row=self._query('SELECT settings FROM kini_private.accounts WHERE id=?',(self.repo.account_id,)).fetchone()
            if not row: raise ReminderStoreError('settings_unavailable')
            return self._compact_times(obj(row['settings']))
        row = self._query('''SELECT a.settings->'household_setup'->'meal_times' AS household_times,
                                  to_jsonb(m)->'reminder_settings' AS member_times
            FROM kini_private.members AS m
            JOIN kini_private.accounts AS a ON a.id=m.account_id
            WHERE m.account_id=? AND m.id=?''', (self.repo.account_id, entity_id(member))).fetchone()
        if not row:
            raise ReminderStoreError('member_unavailable')
        return self._meal_times(row)

    @staticmethod
    def _compact_times(settings):
        return {x['meal_type']: {'enabled': x['enabled'], 'time': x.get('meal_time')}
                for x in settings.get('household_meals', []) if isinstance(x, dict)
                and x.get('meal_type') in {'breakfast', 'lunch', 'dinner'}}

    @staticmethod
    def _meal_times(row):
        try:
            household_times, member_times = [json.loads(value) if isinstance(value, str) else value
                                             for value in (row['household_times'], row['member_times'])]
        except (ValueError, TypeError):
            raise ReminderStoreError('settings_unavailable') from None
        if any(value is not None and not isinstance(value, dict) for value in (household_times, member_times)):
            raise ReminderStoreError('settings_unavailable')
        return {**(household_times or {}), **(member_times or {})}

    def meal_status(self, key):
        self._scope(key.household_id)
        if not self._query('SELECT id FROM kini_private.members WHERE account_id=? AND id=?',
                           (self.repo.account_id, entity_id(key.member_id))).fetchone():
            raise ReminderStoreError('member_unavailable')
        row = self._query('''SELECT status FROM kini_private.meals
            WHERE account_id=? AND member_id=? AND meal_date=? AND meal_slot=?''',
            (self.repo.account_id, entity_id(key.member_id), str(key.meal_date), key.meal_slot)).fetchone()
        status = row['status'] if row else None
        if status is None:
            from .private_deletion import settings,digest,STATE
            deleted=obj(settings(self.repo).get(STATE))
            if digest([entity_id(key.member_id),str(key.meal_date),key.meal_slot]) in deleted.get('slots',[]):
                return 'deleted'
        return self._meal_status(status)

    def _meal_status(self, status):
        if status == 'draft':
            if self.draft == 'hold':
                return 'draft'
            return self.draft
        if status not in (None, 'confirmed', 'skipped'):
            raise ReminderStoreError('meal_status_unavailable')
        return {'confirmed': 'recorded', 'skipped': 'skipped', None: 'unrecorded'}[status]

    def _state(self, row):
        try:
            return self._decode_state(row)
        except (ValueError, KeyError, TypeError):
            raise ReminderStoreError('reminder_state_invalid') from None

    def _decode_state(self, row):
        value = obj(row['details'])
        key = MealKey(self.repo.account_id, entity_id(row['member_id']),
                      date.fromisoformat(value['meal_date']), value['meal_slot'])
        return ReminderState(key, value['status'], value['attempt'], value['revision'],
            datetime.fromisoformat(value['updated_at']),
            datetime.fromisoformat(value['next_due_at']) if value['next_due_at'] else None,
            value['last_action'], value['resolution'])

    def get_reminder(self, key):
        self._scope(key.household_id)
        row = self._query('''SELECT member_id,details FROM kini_private.operation_logs
            WHERE account_id=? AND category='reminder' AND event_name='meal_record_reminder' AND dedupe_key=?''',
            (self.repo.account_id, key.dedupe_key)).fetchone()
        return self._reminder_for_key(row, key)

    def _reminder_for_key(self, row, key):
        value = self._state(row) if row else None
        if value and value.key != key:
            raise ReminderStoreError('reminder_key_invalid')
        return value

    def list_reminders(self, household, meal_date):
        self._scope(household)
        rows = self._query('''SELECT member_id,details FROM kini_private.operation_logs
            WHERE account_id=? AND category='reminder' AND event_name='meal_record_reminder'
              AND details->>'meal_date'=? ORDER BY member_id,dedupe_key''',
            (self.repo.account_id, str(meal_date)))
        return [self._state(row) for row in rows]

    @staticmethod
    def _values(state):
        value = asdict(state)
        value.pop('key')
        value.update(meal_date=str(state.key.meal_date), meal_slot=state.key.meal_slot,
                     updated_at=state.updated_at.isoformat(),
                     next_due_at=state.next_due_at.isoformat() if state.next_due_at else None)
        # Preserve the domain state in details; match the existing SQL status set.
        status = {'notified': 'success', 'resolved': 'cancelled'}.get(state.status, state.status)
        return status, json.dumps(value)

    def insert_reminder(self, state):
        self._scope(state.key.household_id)
        from uuid import uuid4
        return self._query('''INSERT INTO kini_private.operation_logs
            (id,account_id,member_id,category,event_name,dedupe_key,status,details)
            VALUES (?,?,?,'reminder','meal_record_reminder',?,?,?::jsonb)
            ON CONFLICT DO NOTHING''',
            (new_resource_id(self.repo.db,'OL'), self.repo.account_id, entity_id(state.key.member_id), state.key.dedupe_key,
             *self._values(state))).rowcount == 1

    def replace_reminder(self, state, expected_revision):
        self._scope(state.key.household_id)
        return self._query('''UPDATE kini_private.operation_logs SET status=?,details=details || ?::jsonb
            WHERE account_id=? AND member_id=? AND category='reminder'
              AND event_name='meal_record_reminder' AND dedupe_key=?
              AND (details->>'revision')::integer=?''',
            (*self._values(state), self.repo.account_id, entity_id(state.key.member_id),
             state.key.dedupe_key, expected_revision)).rowcount == 1


class EvaluationStore(ReminderStore):
    """Load the current day's inputs together, with the existing conditional writes."""
    def __init__(self, repo, *, draft_policy, meal_date):
        super().__init__(repo, draft_policy=draft_policy)
        self.meal_date = meal_date
        self.member_rows, self.slot_rows = {}, {}

    def members(self, household):
        from .private_deletion import STATE

        self._scope(household)
        rows = self._query('''SELECT m.id AS owner_id, slot.meal_slot, meal.status AS meal_status,
              a.settings->'household_setup'->'meal_times' AS household_times,
              to_jsonb(m)->'reminder_settings' AS member_times,
              a.settings AS account_settings, a.settings->?::text AS deletion_state, l.dedupe_key, l.member_id, l.details
            FROM kini_private.members AS m
            JOIN kini_private.accounts AS a ON a.id=m.account_id
            CROSS JOIN (VALUES ('breakfast'), ('lunch'), ('dinner')) AS slot(meal_slot)
            LEFT JOIN kini_private.meals AS meal ON meal.account_id=m.account_id AND meal.member_id=m.id
              AND meal.meal_date=? AND meal.meal_slot=slot.meal_slot
            LEFT JOIN kini_private.operation_logs AS l ON l.account_id=m.account_id
              AND l.category='reminder' AND l.event_name='meal_record_reminder'
              AND l.dedupe_key=concat('meal_reminder:', m.account_id, ':', m.id, ':', ?::text, ':', slot.meal_slot)
            WHERE m.account_id=?''', (STATE, str(self.meal_date), str(self.meal_date), self.repo.account_id))
        for row in rows:
            member_id = entity_id(row['owner_id'])
            self.member_rows.setdefault(member_id, row)
            self.slot_rows.setdefault((member_id, row['meal_slot']), row)
        return self.member_rows

    def meal_times(self, household, member):
        self._scope(household)
        row = self.member_rows[entity_id(member)]
        if os.getenv('KINI_PRIVATE_STORAGE_VERSION') in {'compact_v1', 'compact_v2'}:
            return self._compact_times(obj(row['account_settings']))
        return self._meal_times(row)

    def meal_status(self, key):
        from .private_deletion import digest

        row = self._slot_row(key)
        status = row['meal_status']
        if status is None and digest([key.member_id, str(key.meal_date), key.meal_slot]) in obj(row['deletion_state']).get('slots', []):
            return 'deleted'
        return self._meal_status(status)

    def get_reminder(self, key):
        row = self._slot_row(key)
        return self._reminder_for_key(row if row['dedupe_key'] is not None else None, key)

    def _slot_row(self, key):
        self._scope(key.household_id)
        if key.meal_date != self.meal_date:
            raise ReminderStoreError('meal_date_unavailable')
        return self.slot_rows[(key.member_id, key.meal_slot)]


def evaluate(repo, config, *, now):
    # Voice delivery is deliberately withheld until a device delivery contract
    # can recheck local listening/paused state immediately before playback.
    store = EvaluationStore(repo, draft_policy=config['draft'], meal_date=to_kst(now).date())
    return evaluate_household(store, repo.account_id, now=now, cooking_state='unknown')


class ListingStore(ReminderStore):
    """One request-local snapshot for listing, never used by response/writes."""
    def list_reminders(self, household, meal_date):
        self._scope(household)
        rows = list(self._query('''SELECT l.member_id,l.details,
            p.id AS listing_member_id,m.status AS listing_meal_status
            FROM kini_private.operation_logs l
            LEFT JOIN kini_private.members p ON p.account_id=l.account_id AND p.id=l.member_id
            LEFT JOIN kini_private.meals m ON m.account_id=l.account_id AND m.member_id=l.member_id
              AND m.meal_date=? AND m.meal_slot=l.details->>'meal_slot'
            WHERE l.account_id=? AND l.category='reminder' AND l.event_name='meal_record_reminder'
              AND l.details->>'meal_date'=? ORDER BY l.member_id,l.dedupe_key''',
            (str(meal_date), self.repo.account_id, str(meal_date))))
        states = [self._state(row) for row in rows]
        self._listing = {state.key: (row['listing_member_id'], row['listing_meal_status'])
                         for state, row in zip(states, rows)}
        return states

    def meal_status(self, key):
        self._scope(key.household_id)
        member, status = self._listing[key]
        if not member:
            raise ReminderStoreError('member_unavailable')
        return self._meal_status(status)


def active(repo, config, *, now):
    if config['after_hours'] == 'hide' and now.astimezone(KST).time().replace(tzinfo=None) > time(21):
        return []
    return [r.to_dict() for r in list_active(ListingStore(repo, draft_policy=config['draft']),
                                            repo.account_id, now=now)]
