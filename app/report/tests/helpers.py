"""시험용 합성 자료 만들기."""
from datetime import date, timedelta
import itertools
import uuid

SIX = ('energy_kcal', 'protein_g', 'carbohydrate_g', 'fat_g', 'sodium_mg', 'sugar_g')
_counter = itertools.count()
ACCOUNT = '00000000-0000-4000-8000-000000000001'
MEMBER = '00000000-0000-4000-8000-0000000000a1'


def member(**overrides):
    row = {'id': MEMBER, 'name': '시험엄마', 'age': 40,
           'profile': {'reference_sex': 'female'}, 'allergy_status': 'none', 'allergies': [],
           'preferences': {'food': []}, 'nutrition_targets': {}}
    row.update(overrides)
    return row


def item(name, values=None, *, status='calculated', fiber=None, feedback=None):
    """values: 영양소 → 섭취량. status='estimated'면 pending + estimate 모양."""
    values = values or {}
    nutrition = {}
    for n in SIX:
        unit = {'energy_kcal': 'kcal', 'sodium_mg': 'mg'}.get(n, 'g')
        if n not in values:
            nutrition[n] = {'status': 'pending', 'amount': None, 'unit': unit, 'reason': 'missing'}
        elif status == 'estimated':
            nutrition[n] = {'status': 'pending', 'amount': None, 'unit': unit, 'reason': 'ai_estimate_unverified',
                            'estimate': {'amount': values[n], 'source': 'openai'}}
        else:
            nutrition[n] = {'status': 'calculated', 'amount': values[n], 'unit': unit, 'basis': {'source': 'test'}}
    out = {'id': str(uuid.uuid4()), 'name': name, 'quantity': 1, 'quantity_type': 'servings', 'nutrition': nutrition}
    if fiber is not None:
        out['extra_nutrition'] = {'fiber_g': {'status': 'calculated', 'amount': fiber, 'unit': 'g', 'basis': {'s': 1}}}
    if feedback:
        out['feedback'] = feedback
    return out


def meal(day, slot, items=None, *, status='confirmed', member_id=MEMBER, feedback=None, updated=None):
    return {'id': str(uuid.uuid4()), 'member_id': member_id, 'meal_date': day, 'meal_slot': slot,
            'status': status, 'items': items or [], 'feedback': feedback or {}, 'revision': 1,
            'updated_at': updated or f'2026-01-01T00:00:{next(_counter) % 60:02d}'}


FULL = {'energy_kcal': 600, 'protein_g': 10, 'carbohydrate_g': 90, 'fat_g': 15, 'sodium_mg': 1200, 'sugar_g': 5}


def full_day(day, menus=('김치찌개', '김치찌개', '김치찌개'), values=FULL, **kw):
    return [meal(day, slot, [item(menu, values, **kw)]) for slot, menu in zip(('breakfast', 'lunch', 'dinner'), menus)]


def week(start: date):
    return [start + timedelta(days=i) for i in range(7)]
