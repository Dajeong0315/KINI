"""미기록 감지 → 냉장고 변화 확인 → 알림 → 먹은 음식 입력·분석 → 최종 확인 저장을 잇는 서비스 (담당: 조민준).

화면·API는 이 클래스만 호출한다. 실제 서버 경로 등록·스케줄 등록은 하지 않는다(김재웅 님 담당).
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
import hashlib
import json
import threading
from typing import Callable, Mapping

from .fridge_activity import FridgeVisionSource, assess_fridge_activity
from .meal_analysis import (HealthProfile, MealAnalyzer, MealInputError, analyze_meal, outbound_request,
                            prepare_input)
from .meal_intake import (IntakeDraft, IntakeError, MealRecordStore, MealSaveRejected, MealSaveUnknown, build_notice,
                          clear_member, confirm_and_save, mark_not_eaten, recheck, retry_save, run_analysis,
                          set_food_input, set_member_intake, set_menu_name, set_mode, start_intake, summary)
from .meal_reminders import (MealKey, ReminderSettingsError, ReminderStoreError, evaluate_household, list_active,
                             resolve_meal_times, respond, to_kst)


@dataclass
class MealRecordService:
    reminders: object                                   # ReminderStore (+ member_profiles·member_names가 있으면 사용)
    fridge: FridgeVisionSource
    meals: MealRecordStore
    analyzer: MealAnalyzer
    profiles: Callable[[str], list[Mapping]]            # 가구 → 구성원 행(id·name·allergy_status·allergies·preferences)

    def __post_init__(self):
        self._drafts: dict[str, IntakeDraft] = {}
        self._lock = threading.Lock()

    # ------------------------------------------------ 구성원
    def health_profiles(self, household_id) -> list[HealthProfile]:
        return [HealthProfile.from_member(row) for row in self.profiles(str(household_id))]

    def names(self, household_id) -> dict[str, str]:
        return {p.member_id: p.name for p in self.health_profiles(household_id)}

    # ------------------------------------------------ SCR-NOTICE-01
    def _activity(self, key: MealKey, now: datetime):
        try:
            meal_time = resolve_meal_times(self.reminders.meal_times(key.household_id, key.member_id))[key.meal_slot]
        except (ReminderStoreError, ReminderSettingsError):
            return None
        if meal_time is None:
            return None
        return assess_fridge_activity(self.fridge, key.household_id, meal_date=key.meal_date,
                                      meal_slot=key.meal_slot, meal_time=meal_time, now=now)

    def evaluate(self, household_id, *, now: datetime, cooking_state: str = 'unknown') -> dict:
        """주기 호출용. 새로 안내할 식사(음성·웹)와 판단 결과를 돌려준다."""
        now = to_kst(now)
        result = evaluate_household(self.reminders, household_id, now=now, cooking_state=cooking_state)
        names = self._safe_names(household_id)
        notices = [build_notice(i, self._activity(i.key, now), names.get(i.key.member_id)) for i in result.intents]
        return {'evaluated_at': now.isoformat(), 'hold_reason': result.hold_reason, 'notices': notices,
                'decisions': [d.to_dict() for d in result.decisions],
                'next_evaluation_at': result.next_evaluation_at.isoformat() if result.next_evaluation_at else None}

    def active_notices(self, household_id, *, now: datetime) -> list[dict]:
        """열린 웹 화면의 알림함. 다른 화면에서 기록된 식사는 닫힌다(FR-115)."""
        now = to_kst(now)
        names = self._safe_names(household_id)
        return [build_notice(i, self._activity(i.key, now), names.get(i.key.member_id))
                for i in list_active(self.reminders, household_id, now=now)]

    def _safe_names(self, household_id) -> dict[str, str]:
        try:
            return self.names(household_id)
        except ReminderStoreError:
            return {}

    def respond(self, household_id, member_id, meal_date: date, meal_slot: str, action: str, *, attempt: int,
                now: datetime) -> dict:
        """알림 응답. record면 기록 초안을 열고, not_eaten이면 그 식사만 '먹지 않음'으로 저장한다."""
        now = to_kst(now)
        key = MealKey(household_id, member_id, meal_date, meal_slot)
        result = respond(self.reminders, key, action, attempt=attempt, now=now)
        body = {'accepted': result.accepted, 'reason': result.reason, 'action': action,
                'next_evaluation_at': result.next_evaluation_at.isoformat() if result.next_evaluation_at else None}
        if result.accepted and action == 'record':
            activity = self._activity(key, now)
            context = {**result.record_context, 'fridge': activity.to_dict() if activity else None,
                       'suggested_mode': 'eating_out' if activity and activity.status == 'unchanged' else None}
            body['draft'] = self.open_draft(context, [member_id])
        elif result.accepted and action == 'not_eaten':
            skip = result.skip_request
            rows = [{'member_id': key.member_id, 'status': 'skipped', 'items': []}]
            digest = hashlib.sha256(json.dumps([key.household_id, key.meal_date.isoformat(), key.meal_slot, rows],
                                               sort_keys=True).encode()).hexdigest()
            try:
                self.meals.save(key.household_id, key.meal_date, key.meal_slot, skip['request_key'], digest, rows, now)
                body['skip_saved'] = True
            except MealSaveUnknown:
                body['skip_saved'] = None          # 결과 불명: 완료로 표시하지 않는다
            except MealSaveRejected as exc:
                body['skip_saved'] = False
                body['message'] = str(exc)
        return body

    # ------------------------------------------------ 바로 분석 (직접 시험용, 저장 없음)
    def quick_analyze(self, household_id, member_ids, text=None, image=None) -> dict:
        """글·사진을 바로 분석한다. 기록·알림 상태는 바꾸지 않는다. 구성원은 같은 가구만 받는다."""
        try:
            meal_input = prepare_input(text, image)
        except MealInputError as exc:
            raise IntakeError(exc.code, exc.message, 'food_input') from None
        profiles = self.health_profiles(household_id)
        wanted = {str(m) for m in member_ids}
        if wanted - {p.member_id for p in profiles}:
            raise IntakeError('member_forbidden', '선택한 구성원 정보를 찾을 수 없어요.', 'members')
        selected = [p for p in profiles if p.member_id in wanted]
        result = analyze_meal(meal_input, selected, self.analyzer).to_dict()
        result['members'] = [{'member_id': p.member_id, 'name': p.name} for p in selected]
        result['sent_to_ai'] = outbound_request(meal_input, selected)
        return result

    # ------------------------------------------------ 간편 기록: 입력 → 분석 → 저장
    def quick_record(self, household_id, member_ids, meal_date: str, meal_slot: str, text=None, image=None) -> dict:
        """글·사진을 받아 바로 분석하고, 고른 구성원마다 1인분으로 채운 기록 초안을 돌려준다.

        저장은 하지 않는다. 사용자가 결과(요약)를 보고 '저장하기'를 눌러야 save(confirmed=True)로 저장된다(FR-072).
        """
        context = {'household_id': str(household_id), 'meal_date': meal_date, 'meal_slot': meal_slot, 'source': 'direct'}
        view = self.open_draft(context, member_ids, 'eating_out')
        draft_id = view['draft_id']
        try:
            self.set_input(draft_id, text, image)
            self.analyze(draft_id)
            for member_id in dict.fromkeys(str(m) for m in member_ids):
                self.set_member(draft_id, member_id, 1)
        except IntakeError:
            self.discard(draft_id)
            raise
        return self.view(draft_id)

    def discard(self, draft_id):
        with self._lock:
            self._drafts.pop(str(draft_id), None)

    def recent(self, household_id, *, today: date, days: int = 7) -> list[dict]:
        """최근 기록(오늘 포함 days일). 이 화면에서 확인·저장한 기록만 보여 준다."""
        names = self._safe_names(household_id)
        rows = self.meals.list_recent(str(household_id), today, days) if hasattr(self.meals, 'list_recent') else []
        for row in rows:
            row['member_name'] = names.get(row['member_id'])
        return rows

    # ------------------------------------------------ SCR-INTAKE-01
    def open_draft(self, context: Mapping, member_ids, mode: str | None = None) -> dict:
        allowed = [p.member_id for p in self.health_profiles(context.get('household_id'))]
        draft = start_intake(context, member_ids, allowed_member_ids=allowed, mode=mode)
        with self._lock:
            self._drafts[draft.draft_id] = draft
        return self.view(draft.draft_id)

    def _get(self, draft_id) -> IntakeDraft:
        with self._lock:
            draft = self._drafts.get(str(draft_id))
        if draft is None:
            raise IntakeError('draft_missing', '기록 화면이 만료됐어요. 알림이나 기록 메뉴에서 다시 열어 주세요.', 'draft')
        return draft

    def _put(self, draft: IntakeDraft) -> dict:
        with self._lock:
            self._drafts[draft.draft_id] = draft
        return self.view(draft.draft_id)

    def view(self, draft_id) -> dict:
        draft = self._get(draft_id)
        return summary(draft, self._safe_names(draft.household_id))

    def set_mode(self, draft_id, mode):
        return self._put(set_mode(self._get(draft_id), mode))

    def set_input(self, draft_id, text=None, image=None):
        return self._put(set_food_input(self._get(draft_id), text, image))

    def analyze(self, draft_id):
        draft = self._get(draft_id)
        return self._put(run_analysis(draft, self.health_profiles(draft.household_id), self.analyzer))

    def set_menu(self, draft_id, name):
        return self._put(set_menu_name(self._get(draft_id), name))

    def set_member(self, draft_id, member_id, quantity, quantity_type='servings', ratio_basis=None, total_servings=None):
        return self._put(set_member_intake(self._get(draft_id), member_id, quantity, quantity_type,
                                           ratio_basis, total_servings))

    def not_eaten(self, draft_id, member_id):
        return self._put(mark_not_eaten(self._get(draft_id), member_id))

    def clear(self, draft_id, member_id):
        return self._put(clear_member(self._get(draft_id), member_id))

    def save(self, draft_id, *, confirmed: bool, now: datetime):
        return self._put(confirm_and_save(self._get(draft_id), self.meals, confirmed=confirmed, now=now))

    def recheck(self, draft_id):
        return self._put(recheck(self._get(draft_id), self.meals))

    def retry(self, draft_id, *, now: datetime):
        return self._put(retry_save(self._get(draft_id), self.meals, now=now))
