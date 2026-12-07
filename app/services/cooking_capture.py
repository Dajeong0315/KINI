"""Interview cooking capture: bounded structured drafts, never raw-text storage.

The reducer has no DB writes; an optional bounded selector can select evidence.
API persistence must independently
revalidate the review against the current household, catalog and safety rules.
"""
import re
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

Identifier = Annotated[str, Field(min_length=1, max_length=160)] | int
Unit = Literal['g', 'kg', 'ml', 'L', '개', '모', '통', '봉', '팩', '장', '알', '송이', '줄기', '쪽', '큰술', '작은술']


class Change(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    ingredient_id: Identifier
    member_id: Identifier | None = None
    operation: Literal['set', 'add', 'exclude'] = 'set'
    quantity: float | None = Field(default=None, ge=0, le=10000, allow_inf_nan=False)
    unit: Unit | None = None
    planned: bool = False
    target_unknown: bool = False
    replacement_source_id: Identifier | None = None
    replacement_source_unknown: bool = False

    @model_validator(mode='after')
    def quantity_basis(self):
        if self.quantity is not None and self.unit is None:
            raise ValueError('Quantity needs a unit')
        if self.operation == 'exclude' and self.quantity is not None:
            raise ValueError('Exclusion is not a quantity')
        return self


class Capture(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    phase: Literal['cooking', 'review', 'confirmed'] = 'cooking'
    changes: list[Change] = Field(default_factory=list, max_length=100)
    participant_ids: list[Identifier] = Field(default_factory=list, max_length=8)
    leftover_ratio: float = Field(default=0, ge=0, le=1, allow_inf_nan=False)
    leftover_declared: bool = False
    missing_segments: int = Field(default=0, ge=0, le=10000)
    unresolved_ingredient: bool = False

    @model_validator(mode='after')
    def unique_changes(self):
        if len(set(self.participant_ids)) != len(self.participant_ids):
            raise ValueError('Duplicate participant')
        keys = [(c.ingredient_id, c.member_id) for c in self.changes]
        if len(set(keys)) != len(keys):
            raise ValueError('Duplicate ingredient change')
        return self


def normalized(text):
    return re.sub(r'[\s,.!?。！？]', '', text).casefold()


def is_question(text):
    return bool(re.search(r'[?？]|(?:넣어도|써도|바꿔도|먹어도|해도)\s*(?:돼|되|괜찮)|될까|할까|넣을까|쓸까|바꿀까|얼마|몇|왜|어떻|알려\s*줘|뭐야|무엇|넣으면|넣는\s*게|넣자|넣어\s*봐|넣어[.!\s]*$', text))


def quantity(text):
    matches = list(re.finditer(r'(\d+(?:\.\d+)?|반|한|두|세|네)\s*(킬로그램|kg|그램|g|밀리리터|ml|리터|L|큰술|작은술|송이|줄기|개|모|통|봉|팩|장|알|쪽)', text, re.I))
    if len(matches) != 1:
        return None, None
    m = matches[0]
    rest = text[:m.start()] + text[m.end():]
    if re.search(r'\d|[-−~∼/]', rest):
        return None, None
    n = {'반': .5, '한': 1., '두': 2., '세': 3., '네': 4.}.get(m[1])
    n = float(m[1]) if n is None else n
    unit = {'그램': 'g', '킬로그램': 'kg', '밀리리터': 'ml', '리터': 'L', 'l': 'L'}.get(m[2].lower(), m[2].lower())
    return (n, unit) if 0 <= n <= 10000 else (None, None)


def matched(text, ingredients):
    """Longest aliases first, at token starts; do not match '파' inside '양파'."""
    found = []
    for item in ingredients:
        for alias in item.get('aliases', [item['name']]):
            for m in re.finditer(re.escape(alias), text):
                if m.start() and text[m.start()-1].isalnum():
                    continue
                found.append((m.start(), m.end(), item))
    chosen = []
    for start, end, item in sorted(found, key=lambda x: (-(x[1]-x[0]), x[0])):
        if any(start < b and end > a for a, b, _ in chosen):
            continue
        chosen.append((start, end, item))
    return [item for _, _, item in sorted(chosen, key=lambda x: x[0])]


def ingredient_clause(text, item, hits):
    """Keep a source exclusion from masking use of the replacement ingredient."""
    positions = []
    for hit in hits:
        spans = [m.start() for alias in hit.get('aliases', [hit['name']])
                 for m in re.finditer(re.escape(alias), text)
                 if not m.start() or not text[m.start()-1].isalnum()]
        if spans:
            positions.append((min(spans), hit['ingredient_id']))
    positions.sort()
    start = next((p for p, key in positions if key == item['ingredient_id']), 0)
    end = next((p for p, _ in positions if p > start), len(text))
    return text[start:end]


def is_exclusion(text):
    return bool(re.search(r'빼|뺐|뺄|제외|안\s*넣|안\s*쓸|넣지\s*않|쓰지\s*않|사용하지\s*않', text))


def review_rows(capture, context):
    names = {i['ingredient_id']: i['name'] for i in context['ingredients']}
    people = {p['id']: p['name'] for p in context.get('participants', [])}
    rows = []
    for c in capture.changes:
        name = names[c.ingredient_id]
        target = f" · {people.get(c.member_id, '대상 확인 필요')}" if c.member_id or c.target_unknown else ''
        amount = '제외' if c.operation == 'exclude' else '양 미상' if c.quantity is None else f'{c.quantity:g}{c.unit}'
        prefix = '추가 ' if c.operation == 'add' else ''
        suffix = ' · 실제 사용 확인 필요' if c.planned else ''
        if c.replacement_source_unknown:
            suffix += ' · 교체할 원래 재료 확인 필요'
        rows.append(f'{name}{target}: {prefix}{amount}{suffix}')
    if capture.missing_segments:
        rows.append(f'수신 누락 {capture.missing_segments}구간 · 빠진 변경을 확인해 주세요')
    if capture.unresolved_ingredient:
        rows.append('재료 인식 누락 · 화면에서 수정하거나 다시 말씀해 주세요')
    rows.append(f'남긴 음식 {capture.leftover_ratio*100:g}%' if capture.leftover_declared else '별도 언급 없음 · 전량 배분 가정')
    rows.append('나머지는 레시피대로 사용 · 함께 먹는 가족을 확인해 주세요')
    return rows


def advance_capture(context, request, *, state_factory, select_step=None):
    from .cooking_dialogue import COMMANDS, StaleDialogue, compact
    state = request.state.model_copy(deep=True) if request.state else state_factory(
        cooking_session_id=context['session_id'], context_version=context['version'])
    if state.cooking_session_id != context['session_id'] or state.context_version != context['version']:
        raise StaleDialogue('조리 내용이 변경됐습니다. 요약을 다시 확인해 주세요.')
    capture = state.capture or Capture(participant_ids=[p['id'] for p in context.get('participants', [])])
    state.capture = capture
    ingredients = {i['ingredient_id']: i for i in context['ingredients']}
    participant_ids = {p['id'] for p in context.get('participants', [])}
    if any(c.ingredient_id not in ingredients or (c.member_id is not None and c.member_id not in participant_ids) for c in capture.changes):
        raise ValueError('Unknown change target')
    if not set(capture.participant_ids) <= participant_ids:
        raise ValueError('Unknown participant')
    answer, effect, reason = '', 'none', None
    action, text = request.action, request.text.strip()
    body = compact(text)
    if action == 'utterance':
        action = next((key for key, values in COMMANDS.items() if body in values), 'utterance') if not is_question(text) else 'utterance'
        if capture.phase == 'review' and not is_question(text) and body in {'맞아저장해', '맞아저장해줘', '응저장해', '저장해줘', '저장해주세요', '저장해', '저장', '확인하고저장', '맞아저장'}:
            action = 'confirm_review'
    if state.mode == 'ended':
        answer = '대화가 종료됐어요.'
    elif action == 'end':
        state.mode = 'ended'
        answer = '조리 기록을 확정하지 않고 대화를 종료했어요.'
    elif action == 'pause':
        state.mode = 'paused'
        answer = '잠시 멈출게.'
    elif action == 'resume':
        state.mode = 'reviewing' if capture.phase == 'review' else 'listening'
        answer = '이어서 들을게.'
    elif action == 'connection_gap':
        capture.missing_segments = min(10000, capture.missing_segments + 1)
        answer = '연결이 끊긴 구간은 마지막에 확인할게.'
    elif state.mode == 'paused' or action in {'silence', 'interrupt'}:
        pass
    elif action == 'start':
        answer = '조리 중 변경한 재료를 말해 줘. 끝나면 한 번에 확인할게.'
    elif action in {'next', 'previous', 'repeat', 'details'}:
        steps = context.get('steps', [])
        if steps:
            state.step_index = min(len(steps)-1, state.step_index+1) if action == 'next' else max(0,state.step_index-1) if action == 'previous' else state.step_index
            answer = ('변경 전 원본 조리법 참고야. ' if capture.changes else '') + steps[state.step_index]
        else:
            answer = '확인된 조리 순서가 없어. 화면의 재료 정보를 확인해 줘.'
    elif action == 'complete':
        capture.phase, state.mode = 'review', 'reviewing'
        effect = 'review_usage'
        unknown = [ingredients[c.ingredient_id]['name'] for c in capture.changes if c.quantity is None and c.operation != 'exclude']
        ask = ' ' + ', '.join(unknown) + '은 얼마나 사용했어? 모르면 양 미상으로 남길 수 있어.' if unknown else ''
        planned = ' 사용 예정으로 말한 재료도 실제로 사용했는지 확인해 줘.' if any(c.planned for c in capture.changes) else ''
        answer = '변경 내용을 정리했어. ' + '. '.join(review_rows(capture, context)) + '.' + ask + planned + ' 맞으면 맞아, 저장해라고 말해 줘.'
    elif action == 'confirm_review':
        if capture.phase != 'review' or capture.unresolved_ingredient or any(c.target_unknown or c.replacement_source_unknown for c in capture.changes):
            answer, reason = '확인할 재료와 가족 대상을 먼저 알려 줘.', 'review_incomplete'
        else:
            # Explicit whole-review confirmation verifies planned uses too.
            for c in capture.changes:
                c.planned = False
            capture.phase = 'confirmed'
            effect, answer = 'save_cooking_review', '조리 내용을 저장할게. 식사 기록은 먹었어라고 알려 줄 때 반영할게.'
    elif action == 'utterance':
        hits = matched(text, context['ingredients'])
        question = is_question(text)
        unsafe = next((i for i in hits if not is_exclusion(ingredient_clause(text, i, hits)) and
                       (i['ingredient_id'] in context.get('blocked_ids', []) or
                       (context.get('safety_check') and context['safety_check'](i)))), None)
        if unsafe:
            answer, reason = f"{unsafe['name']}은 등록된 알레르기나 제한과 충돌해. 사용하지 말고 재료를 확인해 줘.", 'safety_confirmation_required'
        elif question:
            from .cooking_questions import question_reply
            answer, reason = question_reply(text, context, changed=bool(capture.changes), select_step=select_step)
        elif re.search(r'남겨|남길|남겼|남았|남은|보관할', text):
            match = re.search(r'(\d+(?:\.\d+)?)\s*%', text)
            fraction = .5 if re.search(r'절반|반은|반을', text) else float(match[1])/100 if match else None
            if fraction is None or not 0 <= fraction <= 1:
                answer, reason = '남길 양을 전체의 몇 퍼센트인지 알려 줘.', 'leftover_basis_required'
            else:
                capture.leftover_ratio, capture.leftover_declared, answer = fraction, True, '알았어.'
        elif hits and (re.search(r'넣|사용|쓸|썼|빼|뺐|뺄|제외|대신|바꿔|바꾸|교체|변경|아니라|고쳐|줄였|정정|양.*몰|모르겠', text) or
                       (capture.phase == 'review' and quantity(text)[0] is not None)):
            members = [p for p in context.get('participants', []) if p['name'] in text]
            member = members[0]['id'] if len(members) == 1 else None
            target_unknown = len(members) > 1 or (bool(re.search(r'아이|아기|애\s*것|가족.*것', text)) and not members)
            corrected = None
            if re.search(r'아니라|대신|바꿔|바꾸|교체|변경|정정|빼고|제외하고', text) and len(hits) == 2:
                old, target = hits
                if '아니라' in text or '정정' in text:
                    corrected = next((c for c in capture.changes if c.ingredient_id == old['ingredient_id'] and c.member_id == member), None)
                    capture.changes = [c for c in capture.changes if not (c.ingredient_id == old['ingredient_id'] and c.member_id == member)]
                else:
                    capture.changes = [c for c in capture.changes if not (c.ingredient_id == old['ingredient_id'] and c.member_id == member)]
                    capture.changes.append(Change(ingredient_id=old['ingredient_id'], member_id=member, operation='exclude'))
            elif len(hits) == 1:
                target = hits[0]
            else:
                target = None
                answer, reason = '재료별로 나눠서 다시 말해 줄래?', 'ingredient_required'
            if target:
                n, unit = quantity(text)
                if corrected and n is None:
                    n, unit = corrected.quantity, corrected.unit
                excluded = is_exclusion(ingredient_clause(text, target, hits))
                operation = 'exclude' if excluded else 'add' if re.search(r'더|추가', text) else 'set'
                prior = next((c for c in capture.changes if c.ingredient_id == target['ingredient_id'] and c.member_id == member), None)
                if capture.phase == 'review' and prior and not re.search(r'넣|사용|쓸|썼|빼|뺐|뺄|제외|대신|바꿔|바꾸|교체|변경', text):
                    operation = prior.operation
                if corrected and operation == 'set':
                    operation = corrected.operation
                c = Change(ingredient_id=target['ingredient_id'], member_id=member, target_unknown=target_unknown,
                           operation=operation, quantity=None if excluded else n, unit=None if excluded else unit,
                           planned=bool(re.search(r'넣을게|쓸게|사용할게', text)) or bool(corrected and corrected.planned),
                           replacement_source_unknown=len(hits) == 1 and bool(re.search(r'바꿔|바꾸|대신|교체', text)))
                if capture.phase == 'review' and re.search(r'기록.*지워|취소', text):
                    capture.changes = [x for x in capture.changes if not (x.ingredient_id == c.ingredient_id and x.member_id == member)]
                else:
                    prior = next((x for x in capture.changes if x.ingredient_id == c.ingredient_id and x.member_id == member), None)
                    if prior and prior.operation == c.operation == 'add' and re.search(r'더|추가', text):
                        if prior.quantity is not None and c.quantity is not None and prior.unit == c.unit:
                            c.quantity += prior.quantity
                        else:
                            c.quantity, c.unit = None, None
                    capture.changes = [x for x in capture.changes if not (x.ingredient_id == c.ingredient_id and x.member_id == member)] + [c]
                capture.unresolved_ingredient = False
                answer, effect = ('고쳤어.' if '아니라' in text or '정정' in text else '알았어.'), 'draft_updated'
        elif re.search(r'넣|썼|쓸|사용|추가|제외|바꿔|교체|변경', text):
            capture.unresolved_ingredient = True
            answer, reason = '잘 못 들었어. 재료 이름을 다시 말해 줄래?', 'ingredient_required'
        elif capture.phase == 'review' and re.search(r'모르겠|양.*몰', text):
            answer = '양 미상으로 남길게. 계산이 정확하지 않을 수 있어.'
    state.capture = capture = Capture.model_validate(capture.model_dump(mode='json'))
    rows = review_rows(capture, context) if capture.phase in {'review', 'confirmed'} else []
    return {'request_id': request.request_id, 'intent': action, 'answer': answer, 'effect': effect,
            'state': state.model_dump(mode='json'), 'review_rows': rows,
            'ingredient_labels': {c.ingredient_id: ingredients[c.ingredient_id]['name'] for c in capture.changes}, 'reason_code': reason,
            'requires_confirmation': capture.phase == 'review', 'persisted': False,
            'audio': {'listen': state.mode != 'ended', 'speak': bool(answer), 'stop_previous': action != 'silence',
                      'resume_commands_only': state.mode == 'paused'}, 'sources': [],
            'nutrition_status': 'pending' if capture.changes else 'unchanged'}
