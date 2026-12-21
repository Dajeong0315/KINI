"""Interview capture with bounded transient context outside the saved draft.

The reducer has no DB writes; an optional bounded selector can select evidence.
API persistence must independently
revalidate the review against the current household, catalog and safety rules.
"""
import re
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator
from .cooking_questions import explanation_followup, next_step_prefix, question_reply, recipe_help_context, step_reply

Identifier = Annotated[str, Field(min_length=1, max_length=160)] | int
Unit = Literal['g', 'kg', 'ml', 'L', '개', '모', '통', '봉', '팩', '장', '알', '송이', '줄기', '쪽', '큰술', '작은술',
               '스푼', '숟가락', '티스푼', '종이컵']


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
    # Speech transcripts often omit the question mark. Check before parsing a
    # quantity, correcting a previous change or consuming a pending answer.
    if next_step_prefix(text) is not None or explanation_followup(text):
        return True
    if re.search(r'(?:분량|재료량|사용량|중량)(?:이|은|을)?\s*[.!?。！？]?$', text):
        return True
    if re.search(r'기준(?:이|은|을)?\s*(?:뭐|무엇|어떻게|어느|궁금|알려|[.!?。！？\s]*$)|어느\s*정도|어떤\s*상태|무슨\s*뜻|어떻게\s*확인', text):
        return True
    if re.search(r'언제|어떡|어느\s*단계|무슨\s*순서|괜찮을까|(?:몇|\d+)\s*단계|'
                 r'(?:해야|써야|씻어야|헹궈야|넣어야|빼야|익혀야|잘라야|볶아야)\s*(?:해|되|돼|할|하|될)|'
                 r'(?:너무\s*짜|짜요|짠데|싱거워요?|싱거운데|묽은데|되직한데|추가했지|썼지|넣었지)[.!。\s]*$', text):
        return True
    if re.search(r'(?:추가|사용)\s*(?:해도|하면|할까|할지|해\s*볼까|하는\s*게|해\s*볼래|하자)', text):
        return True
    return bool(re.search(r'[?？]|(?:넣어도|써도|바꿔도|먹어도|해도)\s*(?:돼|되|괜찮)|될까|할까|넣을까|쓸까|바꿀까|얼마|몇|왜|어떻|어때|알려\s*(?:줘|주세요)|뭐야|뭐였지|뭐지|뭘\s*해|무엇|넣으면|넣는\s*게|넣자|넣어\s*봐|넣어[.!\s]*$', text))


NUMBER_PATTERN = r'(?:\d+(?:\.\d+)?|[일이삼사오육칠팔구십백천]+|반|한|두|세|네)'
QUANTITY_PATTERN = re.compile(rf'({NUMBER_PATTERN})\s*(킬로그램|kg|그램|g|밀리리터|ml|리터|L|큰\s*술|작은\s*술|숟가락|티\s*스푼|스푼|종이\s*컵|송이|줄기|개|모|통|봉|팩|장|알|쪽)', re.I)
UNITLESS_REPLY = re.compile(rf'(?:{NUMBER_PATTERN}|하나|둘|셋|넷|조금|조금만|쪼금|약간)')


def spoken_number(value):
    fixed = {'반': .5, '한': 1., '두': 2., '세': 3., '네': 4.}
    if value in fixed:
        return fixed[value]
    if re.fullmatch(r'\d+(?:\.\d+)?', value):
        return float(value)
    digits = dict(zip('일이삼사오육칠팔구', range(1,10)))
    total, pending, previous = 0, None, 10000
    for char in value:
        if char in digits:
            if pending is not None:
                return None
            pending = digits[char]
        elif char in '십백천':
            scale = {'십':10,'백':100,'천':1000}[char]
            if scale >= previous:
                return None
            total += (pending if pending is not None else 1)*scale
            pending, previous = None, scale
        else:
            return None
    return float(total+(pending or 0)) if value else None


def quantity(text):
    matches = list(QUANTITY_PATTERN.finditer(text))
    if len(matches) != 1:
        return None, None
    m = matches[0]
    if re.fullmatch(r'[일이삼사오육칠팔구십백천]+', m[1]) and m.start() and re.match(r'[가-힣]', text[m.start()-1]):
        return None, None
    if ((m[1] in {'반', '한', '두', '세', '네'} and re.search(r'(?:열|스물|서른|마흔|쉰|예순|일|이|삼|사|오|육|칠|팔|구|십|백|천)$', text[:m.start()])) or
            re.match(r'\s*반', text[m.end():])):
        return None, None
    rest = text[:m.start()] + text[m.end():]
    if re.search(r'\d|[-−~∼/]', rest):
        return None, None
    n = spoken_number(m[1])
    if n is None:
        return None, None
    spoken_unit = re.sub(r'\s+', '', m[2].lower())
    unit = {'그램': 'g', '킬로그램': 'kg', '밀리리터': 'ml', '리터': 'L', 'l': 'L'}.get(spoken_unit, spoken_unit)
    return (n, unit) if 0 <= n <= 10000 else (None, None)



def explicit_egg_count(text, item):
    # Reviewed countable ingredient only. Never infer grams or units for a bare
    # number, unknown food, container or packaging quantity.
    if item['name'] not in {'달걀', '계란'} or re.search(r'\d|아니|인지|또는|거나|반|그램|그렘|kg|ml', text, re.I):
        return None, None
    # ASR word spacing is variable. Strip only this verified countable noun,
    # then accept an explicit count before a bounded use/addition suffix.
    alias_pattern = '|'.join(re.escape(a) for a in sorted(item.get('aliases', [item['name']]), key=len, reverse=True))
    noun_count = r'(?<![가-힣])(?:'+alias_pattern+r')(?:은|는|이|을|를|도)?\s*(?=하나|둘|셋|넷)'
    if not re.search(noun_count, text):
        return None, None
    surface = re.sub(noun_count, ' ', text)
    matches = list(re.finditer(r'(?<![가-힣])(하나|둘|셋|넷)(?:를|만|는|도)?(?=$|[\s,.!?。！？]|더|추가|넣|썼|쓸|사용)', surface))
    if len(matches) != 1:
        return None, None
    return float({'하나':1,'둘':2,'셋':3,'넷':4}[matches[0][1]]), '알'

def _mentions(text, item):
    for alias in item.get('aliases', [item['name']]):
        if not alias or alias not in text:
            continue
        for match in re.finditer(re.escape(alias), text):
            if match.start() and text[match.start()-1].isalnum():
                continue
            # Don't consume a short prefix of an unknown product (파 in 파프리커,
            # 소세지 in 소세지빵). Keep particles and attached speech quantities.
            if len(alias) == 1 or (alias != item['name'] and alias not in {'계란', '달걀'}) or alias.endswith('소시지'):
                tail = text[match.end():]
                if re.match('[가-힣]', tail) and not re.match(
                        r'(?:(?:은|는|을|를|이랑|랑|와|과|도|만|에|으로|로|하고|가|이)(?=$|[\s\d,.!?。！？]))'
                        r'|넣|더|추가|빼|제외|대신|사용|썼|쓸|말고|좀|얼마|몇|하나|둘|셋|넷', tail
                ) and not QUANTITY_PATTERN.match(tail):
                    continue
            yield match


def matched(text, ingredients):
    """Longest aliases first, at token starts; do not match '파' inside '양파'."""
    found = [(m.start(), m.end(), item) for item in ingredients for m in _mentions(text, item)]
    chosen = []
    for start, end, item in sorted(found, key=lambda x: (-(x[1]-x[0]), x[0])):
        if any(start < b and end > a for a, b, _ in chosen):
            continue
        chosen.append((start, end, item))
    return [item for _, _, item in sorted(chosen, key=lambda x: x[0])]


def _resolve_spelling(text, context):
    """Restrict secondary lookup to a single, explicit, measured ingredient."""
    from .cooking_context import nearby_ingredients
    match = re.fullmatch(
        r'([가-힣]{3,16}?)(?:을|를|은|는|도)?\s*' + QUANTITY_PATTERN.pattern +
        r'\s*(?:더\s*)?(?:넣었어|넣을게|썼어|사용했어|사용할게|추가했어|추가할게|추가해\s*줘)?요?[.!。！]*',
        text, re.I)
    if not match or quantity(text)[0] is None or any(p['name'] in text for p in context.get('participants', [])):
        return [], None
    word = match[1]
    if re.search(r'엄마|아빠|가족|아이|그거|그건|아까|방금|대신|말고|아니', word):
        return [], None
    options = nearby_ingredients(word, context['ingredients'])
    if not options:
        return [], None
    lookup = context.get('public_spellings')
    if len(options) == 1 and lookup and word in lookup(options[0]['name']):
        # aliases() gave this turn a fresh copy. No global or permanent learned aliases.
        options[0]['aliases'].append(word)
        return options, None
    labels = ', '.join(item['name'] for item in options[:3])
    if len(options) == 1:
        return [], f'혹시 {labels}인가요? 맞다면 재료 이름과 양을 함께 알려 주세요.'
    return [], f'비슷한 이름을 찾았어요. {labels} 중에 맞는 재료가 있다면 이름과 양을 함께 알려 주세요.'


def ingredient_clause(text, item, hits):
    """Keep a source exclusion from masking use of the replacement ingredient."""
    positions = []
    for hit in hits:
        spans = [m.start() for m in _mentions(text, hit)]
        if spans:
            positions.append((min(spans), hit['ingredient_id']))
    positions.sort()
    start = next((p for p, key in positions if key == item['ingredient_id']), 0)
    end = next((p for p, _ in positions if p > start), len(text))
    return text[start:end]


def is_exclusion(text):
    return bool(re.search(r'빼|뺐|뺄|제외|말고|안\s*넣|안\s*쓸|넣지\s*않|쓰지\s*않|사용하지\s*않', text))


def _amount_entry(text, item):
    """Only a complete named quantity can omit the action verb."""
    if quantity(text)[0] is None:
        return False
    names = '|'.join(re.escape(a) for a in item.get('aliases', [item['name']]))
    return bool(re.fullmatch(r'(?:' + names + r')(?:은|는|을|를)?\s*' + QUANTITY_PATTERN.pattern
                             + r'(?:\s*(?:더\s*)?넣어)?[.!。！]*', text, re.I))


def _change_reply(changes, ingredients, context, *, prompt_quantity=False):
    people = {p['id']: p['name'] for p in context.get('participants', [])}
    entries = []
    for change in changes:
        name = ingredients[change.ingredient_id]['name']
        if change.member_id in people:
            name = f"{people[change.member_id]} 몫에 {name}"
        if change.operation == 'exclude':
            entries.append(f'{name} 제외했어요.')
            continue
        amount = f' {change.quantity:g}{change.unit}' if change.quantity is not None else ''
        if change.planned:
            entries.append(f'{name}{amount} 사용 예정으로 기록했어요.')
        elif change.operation == 'add':
            entries.append(f'{name} 추가량은 총{amount}입니다.' if amount else f'{name} 추가했어요.')
        else:
            entries.append(f'{name}{amount} 사용을 기록했어요.')
    answer = ' '.join(entries)
    if prompt_quantity:
        answer += ' 사용량은 단위와 함께 이어서 말하거나 조리 완료 화면에서 입력해 주세요.'
    elif any(c.quantity is None and c.operation != 'exclude' for c in changes):
        answer += ' 조리 완료 화면에서 사용량을 수정할 수 있어요.'
    return answer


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
        elif c.replacement_source_id is not None:
            suffix += f" · {names.get(c.replacement_source_id, '원래 재료')} 대신 사용"
        rows.append(f'{name}{target}: {prefix}{amount}{suffix}')
    if capture.missing_segments:
        rows.append(f'수신 누락 {capture.missing_segments}구간 · 빠진 변경을 확인해 주세요')
    if capture.unresolved_ingredient:
        rows.append('재료 인식 누락 · 화면에서 수정하거나 다시 말씀해 주세요')
    if capture.leftover_declared:
        rows.append(f'남긴 음식 {capture.leftover_ratio*100:g}%')
    rows.append('나머지는 레시피대로 기록해요')
    return rows


def advance_capture(context, request, *, state_factory, select_step=None, interpret=None, explain_step=None):
    from .cooking_dialogue import COMMANDS, StaleDialogue, compact
    from .cooking_context_parse import simple_compound, explicit_restatement
    from .cooking_context import (CookingContext, Target, aliases, key, validate_memory, next_question,
                                  remember, resolve_followup, track_missing_quantity)
    context = aliases(context)
    state = request.state.model_copy(deep=True) if request.state else state_factory(
        cooking_session_id=context['session_id'], context_version=context['version'])
    if state.cooking_session_id != context['session_id'] or state.context_version != context['version']:
        raise StaleDialogue('조리 내용이 변경됐습니다. 요약을 다시 확인해 주세요.')
    capture = state.capture or Capture(participant_ids=[p['id'] for p in context.get('participants', [])])
    state.capture = capture
    state.conversation_context = memory = state.conversation_context or CookingContext()
    validate_memory(memory, context, capture)
    before = {key(c): c.model_dump(mode='json') for c in capture.changes}
    pending_before = memory.pending_question.model_dump() if memory.pending_question else None
    ingredients = {i['ingredient_id']: i for i in context['ingredients']}
    participant_ids = {p['id'] for p in context.get('participants', [])}
    if any(c.ingredient_id not in ingredients or (c.member_id is not None and c.member_id not in participant_ids) for c in capture.changes):
        raise ValueError('Unknown change target')
    if not set(capture.participant_ids) <= participant_ids:
        raise ValueError('Unknown participant')
    answer, effect, reason = '', 'none', None
    action, text = request.action, request.text.strip()
    body = compact(text)
    question = action == 'utterance' and is_question(text)
    if action == 'utterance':
        command = next((key for key, values in COMMANDS.items() if body in values), 'utterance')
        previous_help, _ = recipe_help_context(state, context.get('steps') or [])
        followup = previous_help is not None and explanation_followup(text)
        if not followup and (not question or command in {'repeat', 'details', 'next', 'previous'}):
            action = command
        if capture.phase == 'review' and not question and body in {'맞아저장해', '맞아저장해줘', '응저장해', '저장해줘', '저장해주세요', '저장해', '저장', '확인하고저장', '맞아저장'}:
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
        answer = '레시피 분량이나 다음 단계가 궁금하면 물어봐. 변경한 재료는 끝나면 한 번에 확인할게.'
    elif action in {'next', 'previous', 'repeat', 'details'}:
        answer, reason = step_reply(context, capture, state, action)
    elif action == 'complete':
        capture.phase, state.mode = 'review', 'reviewing'
        effect = 'review_usage'
        ask = next_question(capture, memory, context)
        ask = ' ' + ask if ask else ''
        planned = ' 사용 예정으로 말한 재료도 실제로 사용했는지 확인해 줘.' if any(c.planned for c in capture.changes) else ''
        answer = '변경 내용을 정리했어. ' + '. '.join(review_rows(capture, context)) + '.' + ask + planned + ' 화면에서 확인하고 조리 기록 저장을 눌러 줘.'
    elif action == 'confirm_review':
        if capture.phase != 'review' or capture.unresolved_ingredient or any(c.target_unknown or c.replacement_source_unknown for c in capture.changes):
            answer, reason = '확인할 재료와 가족 대상을 먼저 알려 줘.', 'review_incomplete'
        else:
            # Explicit whole-review confirmation verifies planned uses too.
            for c in capture.changes:
                c.planned = False
            capture.phase = 'confirmed'
            effect, answer = 'save_cooking_review', '조리 내용을 저장할게. 먹은 양은 영양 관리에서 입력해 줘.'
    elif action == 'utterance':
        named_text = text.replace('포장두부', '포장 두부') if question else text
        hits = matched(named_text, context['ingredients'])
        spelling_prompt = None
        if not hits and not question:
            hits, spelling_prompt = _resolve_spelling(text, context)
        amount_entry = len(hits) == 1 and _amount_entry(text, hits[0])
        question = question and not amount_entry
        unsafe = next((i for i in hits if (question or not is_exclusion(ingredient_clause(text, i, hits))) and
                       (i['ingredient_id'] in context.get('blocked_ids', []) or
                       (context.get('safety_check') and context['safety_check'](i)))), None)
        if unsafe:
            answer, reason = f"{unsafe['name']}은 등록된 알레르기나 제한과 충돌해. 사용하지 말고 재료를 확인해 줘.", 'safety_confirmation_required'
        elif question:
            answer, reason = question_reply(text, context, capture, state, hits, select_step, explain_step)
        elif spelling_prompt:
            capture.unresolved_ingredient = True
            answer, reason = spelling_prompt, 'ingredient_required'
        elif re.search(r'안\s*추가|추가\s*(?:안|하지|금지|취소|말고|없이)|추가해\s*보지|(?:넣|빼|쓰|사용하)지\s*(?:마|말)', text):
            answer, reason = '변경하지 않았어요. 기존 기록을 유지할게요.', 'context_required'
        elif (followup := resolve_followup(text, capture, memory, context)) is not None:
            answer = followup
            effect = 'draft_updated' if before != {key(c): c.model_dump(mode='json') for c in capture.changes} else 'none'
            if capture.phase == 'review':
                ask = next_question(capture, memory, context)
                pending_after = memory.pending_question.model_dump() if memory.pending_question else None
                if ask and (effect == 'draft_updated' or pending_before != pending_after):
                    answer += ' ' + ask
        elif (restatement := explicit_restatement(text, context, capture)) is not None:
            old, new = restatement
            capture.changes = [c for c in capture.changes if key(c) != key(old)] + [new]
            memory.quantity_skipped = [t for t in memory.quantity_skipped if key(t) != key(old)]
            capture.unresolved_ingredient = False
            memory.pending_question = None
            answer, effect = '고쳤어.', 'draft_updated'
        elif (compound := simple_compound(text, context, capture)) is not None:
            targets = {key(c) for c in compound}
            capture.changes = [c for c in capture.changes if key(c) not in targets] + compound
            memory.quantity_skipped = [t for t in memory.quantity_skipped if key(t) not in targets]
            capture.unresolved_ingredient = False
            memory.pending_question = None
            answer, effect = '알았어.', 'draft_updated'
        elif (re.search(r'그거|그건|그\s*재료|아까\s*거|방금\s*거', text) or len(hits) > 2 or
              (len(hits) > 1 and (len(QUANTITY_PATTERN.findall(text)) > 1 or
               not re.search(r'아니라|말고|대신|바꿔|바꾸|교체|변경|정정|빼고|제외하고', text))) or
              (not hits and re.search(r'넣|썼|쓸|사용|추가|더', text))):
            # An unregistered family role cannot be resolved from model output.
            # Ask for the selected person's name without spending a model turn.
            unknown_family = (re.search(r'(?<![가-힣A-Za-z0-9_])(?:엄마|아빠|아이|아기)\s*(?:것|꺼|거|에게|한테|의)|가족.*것', text) and not any(
                alias in text for p in context.get('participants', [])
                for alias in p.get('aliases', [p['name']])))
            semantic = interpret(text, context, state) if interpret and not unknown_family else None
            if semantic and semantic['intent'] == 'unsafe':
                answer, reason = '등록된 알레르기나 제한과 충돌해. 사용하지 말고 재료를 확인해 줘.', 'safety_confirmation_required'
            elif semantic and semantic['intent'] in {'record', 'correct', 'cancel'} and not semantic['clarification']:
                removed = set(semantic['remove']) | {key(c) for c in semantic['changes']}
                capture.changes = [c for c in capture.changes if key(c) not in removed] + semantic['changes']
                memory.quantity_skipped = [t for t in memory.quantity_skipped if key(t) not in removed]
                capture.unresolved_ingredient = False
                memory.last_target = Target(ingredient_id=semantic['changes'][-1].ingredient_id,
                                            member_id=semantic['changes'][-1].member_id) if semantic['changes'] else None
                memory.pending_question = None
                answer, effect = ('알았어.' if semantic['intent'] == 'record' else '고쳤어.'), 'draft_updated'
            elif semantic and semantic['intent'] == 'question':
                answer, reason = question_reply(text, context, capture, state, hits, select_step, explain_step)
            else:
                capture.unresolved_ingredient = True
                answer, reason = ('재료를 찾지 못했어요. 재료 이름과 양을 다시 알려 주세요.', 'ingredient_required') if not hits and not memory.last_target else (
                    '변경할 재료와 가족 대상을 하나씩 다시 말해 줄래?', 'context_required')
        elif re.search(r'남겨|남길|남겼|남았|남은|보관할', text):
            match = re.search(r'(\d+(?:\.\d+)?)\s*%', text)
            fraction = .5 if re.search(r'절반|반은|반을', text) else float(match[1])/100 if match else None
            if fraction is None or not 0 <= fraction <= 1:
                answer, reason = '남길 양을 전체의 몇 퍼센트인지 알려 줘.', 'leftover_basis_required'
            else:
                capture.leftover_ratio, capture.leftover_declared, answer = fraction, True, '알았어.'
        elif hits and (amount_entry or re.search(r'넣|사용|쓸|썼|빼|뺐|뺄|제외|대신|바꿔|바꾸|교체|변경|아니라|말고|고쳐|줄였|정정|양.*몰|모르겠', text) or
                       re.search(r'추가(?:\s*(?:해\s*(?:줘|주세요|주라|줄래)?|했(?:어|어요|습니다)?|할게요?|함))?[.!\s。！]*$', text) or
                       (capture.phase == 'review' and quantity(text)[0] is not None)):
            members = [p for p in context.get('participants', []) if p['name'] in text]
            member = members[0]['id'] if len(members) == 1 else None
            target_unknown = len(members) > 1 or (bool(re.search(r'아이|아기|애\s*것|가족.*것', text)) and not members)
            corrected = None
            if re.search(r'아니라|말고|대신|바꿔|바꾸|교체|변경|정정|빼고|제외하고', text) and len(hits) == 2:
                old, target = hits
                if ('아니라' in text or '정정' in text or ('말고' in text and re.search(r'아니|이었어|였어', text))):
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
                if n is None:
                    n, unit = explicit_egg_count(text, target)
                if corrected and n is None:
                    n, unit = corrected.quantity, corrected.unit
                excluded = is_exclusion(ingredient_clause(text, target, hits))
                operation = 'exclude' if excluded else 'add' if re.search(r'더|추가', text) else 'set'
                prior = next((c for c in capture.changes if c.ingredient_id == target['ingredient_id'] and c.member_id == member), None)
                if capture.phase == 'review' and prior and not re.search(r'넣|사용|쓸|썼|추가|빼|뺐|뺄|제외|대신|바꿔|바꾸|교체|변경', text):
                    operation = prior.operation
                if corrected and operation == 'set':
                    operation = corrected.operation
                c = Change(ingredient_id=target['ingredient_id'], member_id=member, target_unknown=target_unknown,
                           operation=operation, quantity=None if excluded else n, unit=None if excluded else unit,
                           planned=bool(re.search(r'넣을게|쓸게|사용할게|추가할게', text)) or bool(corrected and corrected.planned),
                           replacement_source_unknown=len(hits) == 1 and bool(re.search(r'바꿔|바꾸|대신|교체', text)))
                memory.quantity_skipped = [t for t in memory.quantity_skipped if key(t) != key(c)]
                if capture.phase == 'review' and re.search(r'기록.*지워|취소', text):
                    capture.changes = [x for x in capture.changes if not (x.ingredient_id == c.ingredient_id and x.member_id == member)]
                else:
                    prior = next((x for x in capture.changes if x.ingredient_id == c.ingredient_id and x.member_id == member), None)
                    if prior and prior.operation in {'add', 'set'} and c.operation == 'add' and re.search(r'더|추가', text):
                        c.operation = prior.operation
                        if prior.quantity is not None and c.quantity is not None and prior.unit == c.unit:
                            c.quantity += prior.quantity
                        else:
                            c.quantity, c.unit = None, None
                    capture.changes = [x for x in capture.changes if not (x.ingredient_id == c.ingredient_id and x.member_id == member)] + [c]
                capture.unresolved_ingredient = False
                answer, effect = ('고쳤어.' if '아니라' in text or '정정' in text else '알았어.'), 'draft_updated'
        elif re.search(r'넣|썼|쓸|사용|추가|제외|바꿔|교체|변경', text):
            capture.unresolved_ingredient = True
            answer, reason = '재료를 찾지 못했어요. 재료 이름과 양을 다시 알려 주세요.', 'ingredient_required'
        elif capture.phase == 'review' and re.search(r'모르겠|양.*몰', text):
            answer = '양 미상으로 남길게. 계산이 정확하지 않을 수 있어.'
        else:
            answer = '재료와 사용량을 함께 알려 주세요. 예를 들어 “소금 3g 추가해 줘”처럼요.'
    state.capture = capture = Capture.model_validate(capture.model_dump(mode='json'))
    changed = [c for c in capture.changes if before.get(key(c)) != c.model_dump(mode='json')]
    if (capture.phase == 'cooking' and state.mode not in {'paused', 'ended'}
            and action in {'utterance', 'next', 'previous', 'repeat', 'details'}):
        # A new topic expires the shortcut, even if it did not change the draft.
        if changed or not UNITLESS_REPLY.fullmatch(body):
            track_missing_quantity(capture, memory, changed)
    if changed:
        c = changed[-1]
        memory.last_target = Target(ingredient_id=c.ingredient_id, member_id=c.member_id)
        if answer in {'알았어.', '고쳤어.'}:
            answer = _change_reply(changed, ingredients, context, prompt_quantity=bool(
                capture.phase == 'cooking' and memory.pending_question))
    validate_memory(memory, context, capture)
    if capture.phase == 'review' and memory.pending_question:
        pending = next((c for c in capture.changes if key(c) == key(memory.pending_question)), None)
        if pending and memory.pending_question.kind == 'quantity' and pending.quantity is not None:
            next_question(capture, memory, context)
    if capture.phase == 'confirmed' or state.mode == 'ended':
        state.conversation_context = None
    elif request.action not in {'silence', 'interrupt', 'connection_gap'} and state.mode != 'paused':
        remember(memory, request, answer)
        state.conversation_context = CookingContext.model_validate(memory.model_dump(mode='json'))
    rows = review_rows(capture, context) if capture.phase in {'review', 'confirmed'} else []
    return {'request_id': request.request_id, 'intent': action, 'answer': answer, 'effect': effect,
            'state': state.model_dump(mode='json'), 'review_rows': rows,
            'ingredient_labels': {c.ingredient_id: ingredients[c.ingredient_id]['name'] for c in capture.changes}, 'reason_code': reason,
            'requires_confirmation': capture.phase == 'review', 'persisted': False,
            'audio': {'listen': state.mode != 'ended', 'speak': bool(answer), 'stop_previous': action != 'silence',
                      'resume_commands_only': state.mode == 'paused'}, 'sources': [],
            'nutrition_status': 'pending' if capture.changes else 'unchanged'}
