"""합성 시연 가구 (담당: 조민준). 실제 사용자 정보가 아니다.

kini_private.meals 저장 계약(validation.sql)과 같은 모양으로 만든다.
- nutrition: 6종 상태(calculated는 amount·basis, pending은 amount=null·reason[·estimate])
- 식이섬유는 extra_nutrition.fiber_g
- 메뉴 영양값은 시연용 고정값이며 실제 영양 근거가 아니다.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import json
import random
import uuid

_NS = uuid.uuid5(uuid.NAMESPACE_URL, 'kini:meal-report:sample')
SAMPLE_ACCOUNT_ID = str(uuid.uuid5(_NS, 'account'))
SIX = ('energy_kcal', 'protein_g', 'carbohydrate_g', 'fat_g', 'sodium_mg', 'sugar_g')
UNITS = {'energy_kcal': 'kcal', 'sodium_mg': 'mg'}

# 메뉴 → (열량, 단백질, 탄수화물, 지방, 나트륨, 당류, 식이섬유) 1인분 시연값
MENUS = {
    '김치찌개': (250, 15, 10, 15, 1900, 4, 3), '된장찌개': (180, 12, 12, 9, 1600, 3, 4),
    '비빔밥': (600, 20, 90, 15, 1000, 8, 6), '라면': (500, 10, 79, 16, 1790, 4, 3),
    '제육볶음': (550, 30, 20, 38, 1300, 15, 2), '고등어구이 정식': (650, 32, 85, 18, 1100, 4, 4),
    '돈가스': (700, 30, 60, 35, 1200, 6, 2), '김밥': (480, 12, 75, 12, 1100, 5, 3),
    '닭가슴살 샐러드': (250, 30, 12, 9, 450, 5, 4), '토스트와 우유': (400, 15, 50, 15, 500, 12, 2),
    '떡볶이': (480, 9, 95, 6, 1300, 22, 2), '시리얼': (300, 8, 55, 5, 250, 14, 3),
    '짜장면': (800, 20, 120, 25, 2400, 15, 5), '잡곡밥과 나물': (450, 14, 80, 8, 700, 4, 8),
    '가지볶음 정식': (480, 10, 80, 12, 900, 6, 5),
}

MEMBERS = [
    {'key': 'mom', 'name': '엄마', 'age': 45,
     'profile': {'reference_sex': 'female', 'height_cm': 160, 'weight_kg': 58, 'activity_level': 'low_active'},
     'allergy_status': 'none', 'allergies': [],
     'preferences': {'food': [{'kind': 'health_condition', 'value': '고혈압'}, {'kind': 'dislike', 'value': '가지'}]},
     'nutrition_targets': {},
     'plan': {'breakfast': (['토스트와 우유', '시리얼'], 0.45), 'lunch': (['김밥', '비빔밥', '라면', '짜장면', '된장찌개'], 0.05),
              'dinner': (['김치찌개', '김치찌개', '된장찌개', '제육볶음', '고등어구이 정식'], 0.0)}},
    {'key': 'son', 'name': '아들', 'age': 15,
     'profile': {'reference_sex': 'male'},
     'allergy_status': 'declared', 'allergies': ['땅콩'],
     'preferences': {'food': [{'kind': 'like', 'value': '돈가스'}]},
     'nutrition_targets': {},
     'plan': {'breakfast': (['시리얼', '토스트와 우유'], 0.15), 'lunch': (['돈가스', '떡볶이', '김밥', '라면'], 0.0),
              'dinner': (['제육볶음', '돈가스', '김치찌개', '닭가슴살 샐러드', '잡곡밥과 나물'], 0.0)}},
]


def _item(menu: str, quantity: float, estimated: bool, sugar_known: bool, key: str) -> dict:
    values = dict(zip((*SIX, 'fiber_g'), MENUS[menu]))
    nutrition = {}
    for n in SIX:
        unit = UNITS.get(n, 'g')
        amount = round(values[n] * quantity, 1)
        if estimated:
            nutrition[n] = {'status': 'pending', 'amount': None, 'unit': unit, 'reason': 'ai_estimate_unverified',
                            'estimate': {'amount': amount, 'source': 'openai'}}
        elif n == 'sugar_g' and not sugar_known:
            nutrition[n] = {'status': 'pending', 'amount': None, 'unit': unit, 'reason': 'recipe_sugar_unavailable'}
        else:
            nutrition[n] = {'status': 'calculated', 'amount': amount, 'unit': unit,
                            'basis': {'source': 'sample_recipe', 'servings': quantity}}
    fiber = round(values['fiber_g'] * quantity, 1)
    extra = ({'status': 'pending', 'amount': None, 'unit': 'g', 'reason': 'ai_estimate_unverified',
              'estimate': {'amount': fiber, 'source': 'openai'}} if estimated else
             {'status': 'calculated', 'amount': fiber, 'unit': 'g', 'basis': {'source': 'sample_recipe'}})
    return {'id': str(uuid.uuid5(_NS, key)), 'name': menu, 'quantity': quantity, 'quantity_type': 'servings',
            'nutrition': nutrition, 'extra_nutrition': {'fiber_g': extra},
            'entry': {'mode': 'manual', 'source': 'sample', 'foods': [menu]}}


def sample_household(start: date = date(2026, 10, 26), end: date = date(2026, 12, 6), seed: int = 7) -> dict:
    rng = random.Random(seed)
    members, meals = [], []
    for spec in MEMBERS:
        member_id = str(uuid.uuid5(_NS, spec['key']))
        members.append({k: v for k, v in spec.items() if k not in ('key', 'plan')} | {'id': member_id})
        day = start
        while day <= end:
            for slot, (choices, skip_rate) in spec['plan'].items():
                roll = rng.random()
                key = f'{spec["key"]}:{day}:{slot}'
                stamp = datetime.combine(day, datetime.min.time(), timezone.utc).isoformat()
                base = {'id': str(uuid.uuid5(_NS, key)), 'member_id': member_id, 'meal_date': day.isoformat(),
                        'meal_slot': slot, 'feedback': {}, 'revision': 1, 'updated_at': stamp}
                if roll < 0.12:
                    continue                                              # 기록 없음
                if roll < 0.15:
                    meals.append({**base, 'status': 'draft', 'items': []})
                    continue
                if rng.random() < skip_rate:
                    meals.append({**base, 'status': 'skipped', 'items': []})
                    continue
                menu = rng.choice(choices)
                quantity = rng.choice((1, 1, 1, 0.5, 1.5))
                item = _item(menu, quantity, rng.random() < 0.3, menu not in ('떡볶이', '짜장면'), key)
                feedback = {}
                if menu == '라면' and spec['key'] == 'mom' and rng.random() < 0.6:
                    feedback = {'taste': 'bad'}
                elif menu in ('돈가스', '제육볶음') and rng.random() < 0.5:
                    feedback = {'taste': 'good'}
                meals.append({**base, 'status': 'confirmed', 'items': [item], 'feedback': feedback})
            day += timedelta(days=1)
    return {'accounts': [{'id': SAMPLE_ACCOUNT_ID, 'household_name': '시연 가구(합성)', 'members': members,
                          'meals': meals}]}


if __name__ == '__main__':
    print(json.dumps(sample_household(), ensure_ascii=False, indent=1))
