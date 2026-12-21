"""Answer read-only inventory questions from the current account's stock lots."""
from collections import defaultdict
from datetime import date
from decimal import Decimal, ROUND_HALF_UP
import re

from .meal_reporting import eaten_time, kst_today


LIST_QUESTION = re.compile(
    r'^(?:키니[야아]?\s*)?(?:지금\s*|현재\s*)?(?:우리\s*|집에\s*)?'
    r'(?:냉장고(?:에|에는|\s*안에|\s*속에)?\s*)?(?:있는\s*|남은\s*)?'
    r'(?:(?:뭐|무엇|어떤|무슨)\s*(?:식재료|재료)?(?:가|이)?\s*(?:있|남|보관)|'
    r'(?:전체\s*)?(?:재고|식재료|재료)\s*(?:목록|알려|보여|전체|현황)|목록)'
)
SAFETY_QUESTION = re.compile(r'먹어도|먹을\s*수|상했|상한|괜찮|안전|신선|보관.*(?:가능|돼|되|할\s*수)')
LOCATION_LABELS = {'fridge': '냉장', 'refrigerator': '냉장', 'refrigerated': '냉장', 'freezer': '냉동',
                   'frozen': '냉동', 'ambient': '상온', 'pantry': '실온'}
ALIASES = {'달걀': '계란', '계란': '달걀'}


def _mentions(question, name):
    if not name or not name.strip():
        return False
    parts = re.split(r'\s+', name.strip())
    label = r'\s*'.join(re.escape(part) for part in parts)
    # Require a complete label; 고추장 must not match 고추 and 두부면 must
    # not match 두부. Korean particles and common question endings may attach.
    suffix = r'(?:이랑|은|는|이|가|을|를|도|랑|하고|와|과|의|만|좀)?(?:\s|[?!.。,，]|$|남|있|없|얼마|몇|언제|보관|소비기한|유통기한|먹어도)'
    return re.search(r'(?<![가-힣A-Za-z0-9])' + label + r'(?=' + suffix + ')', question, re.I) is not None


def _quantity(value, unit, *, approximate=False):
    amount = Decimal(str(value))
    increment = Decimal('0.01')
    if 0 < amount < increment:
        return f'0.01{unit} 미만'
    displayed = amount.quantize(increment, rounding=ROUND_HALF_UP)
    prefix = '약 ' if approximate or displayed != amount else ''
    return f'{prefix}{displayed.normalize():f}{unit}'


def _lot(item, today):
    received = eaten_time(item.get('received_at'))
    days = (today - received.date()).days if received else None
    try:
        expires = date.fromisoformat(str(item.get('expires_on') or item.get('expiry_date') or '')[:10])
    except ValueError:
        expires = None
    stored_location = item.get('storage_location')
    location = LOCATION_LABELS.get(stored_location, stored_location)
    if not location and item.get('fridge_id'):
        location = '냉장고'
    return {
        'id': item['id'], 'name': item['name'], 'quantity': item['quantity'], 'unit': item['unit'],
        'quantity_g': item.get('quantity_g'), 'mass_basis_source': item.get('mass_basis_source'),
        'received_at': received.date().isoformat() if received and days >= 0 else None,
        'storage_days': days if days is not None and days >= 0 else None,
        'expiry_date': expires.isoformat() if expires else None,
        'expiry_days': (expires - today).days if expires else None,
        'location': location,
    }


def _lot_description(lot):
    quantity = _quantity(lot['quantity'], lot['unit'])
    if lot['quantity_g'] is not None and lot['unit'] != 'g':
        approximate = lot['mass_basis_source'] in {'ingredient_reference', 'tofu_pack_default'}
        quantity += f'({_quantity(lot["quantity_g"], "g", approximate=approximate)})'
    days = lot['storage_days']
    stored = '입고일 미확인' if days is None else '오늘 입고' if days == 0 else f'보관 {days}일째'
    expiry_days = lot['expiry_days']
    expiry = ('소비기한 미확인' if expiry_days is None else
              f'기록된 소비기한 {lot["expiry_date"]}, ' +
              ('오늘까지' if expiry_days == 0 else f'{expiry_days}일 남음' if expiry_days > 0 else f'{-expiry_days}일 경과'))
    return f'{quantity}, {stored}, {lot["location"] or "보관 위치 미확인"}, {expiry}'


def answer_inventory_question(question, items, *, today=None):
    today = today or kst_today()
    stock = [item for item in items if item.get('quantity') is not None and item['quantity'] > 0]
    matched = []
    for item in stock:
        names = {item['name'], item.get('canonical_name')}
        names.update(ALIASES.get(name) for name in tuple(names))
        if any(_mentions(question, name) for name in names):
            matched.append(item)
    listing = not matched and LIST_QUESTION.search(question)
    if listing:
        matched = stock
    lots = [_lot(item, today) for item in matched]
    groups = defaultdict(list)
    for lot in lots:
        groups[lot['name']].append(lot)
    if groups:
        lines = []
        for name, entries in list(groups.items())[:10]:
            totals = defaultdict(Decimal)
            for lot in entries:
                totals[lot['unit']] += Decimal(str(lot['quantity']))
            total = '과 '.join(_quantity(value, unit) for unit, value in totals.items())
            if listing:
                lines.append(f'{name} {total}')
            else:
                details = '. '.join(_lot_description(lot) for lot in entries[:10])
                remainder = f'. 그 외 입고분 {len(entries)-10}건' if len(entries) > 10 else ''
                lines.append(f'현재 등록된 재고에 {name} {total} 남아 있어요. {details}{remainder}.')
        answer = ('현재 등록된 재고는 ' + ', '.join(lines) + '입니다.' if listing else ' '.join(lines))
        if len(groups) > 10:
            answer += ' 나머지는 식재료 화면에서 확인해 주세요.'
    elif listing or not stock:
        answer = '현재 등록된 잔여 재고가 없습니다.'
    else:
        answer = '질문하신 식재료는 현재 등록된 잔여 재고에서 확인되지 않아요. 이름이나 실제 냉장고 상태를 확인해 주세요.'
    if SAFETY_QUESTION.search(question):
        answer += ' 등록된 수량과 날짜만으로 섭취 안전을 판단할 수 없어요. 실제 상태와 제품 표시를 확인해 주세요.'
    return {'answer': answer, 'answer_source': 'household_inventory', 'selected_items': lots[:100],
            'model': None}
