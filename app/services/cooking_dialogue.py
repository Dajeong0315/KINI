"""Transient cooking dialogue. Never writes stock, meals, or conversation text."""
from typing import Literal
import re

from pydantic import BaseModel, ConfigDict, Field, model_validator


class StrictModel(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)


class DraftQuantity(StrictModel):
    ingredient_id: int = Field(gt=0)
    quantity: float = Field(ge=0, le=1000000, allow_inf_nan=False)
    unit: Literal['개', '모', '통', '봉', '팩', '장', '알', '송이', '줄기', '쪽']


class DialogueState(StrictModel):
    cooking_session_id: int = Field(gt=0)
    context_version: str = Field(min_length=64, max_length=64)
    mode: Literal['listening', 'paused', 'ended'] = 'listening'
    step_index: int = Field(default=0, ge=0, le=1000)
    draft: list[DraftQuantity] = Field(default_factory=list, max_length=100)
    pending_ingredient_id: int | None = Field(default=None, gt=0)

    @model_validator(mode='after')
    def unique_ingredients(self):
        if len({item.ingredient_id for item in self.draft}) != len(self.draft):
            raise ValueError('Duplicate draft ingredients')
        return self


class DialogueRequest(StrictModel):
    request_id: str = Field(min_length=1, max_length=80, pattern=r'^[A-Za-z0-9_-]+$')
    action: Literal['start', 'utterance', 'next', 'previous', 'repeat', 'details',
                    'pause', 'resume', 'end', 'interrupt', 'silence', 'complete']
    text: str = Field(default='', max_length=500)
    state: DialogueState | None = None

    @model_validator(mode='after')
    def text_only_for_utterance(self):
        if self.action == 'utterance' and not self.text.strip():
            raise ValueError('Empty utterance')
        if self.action != 'utterance' and self.text:
            raise ValueError('Unexpected transcript')
        if self.action != 'start' and self.state is None:
            raise ValueError('Start the dialogue first')
        return self


class StaleDialogue(ValueError):
    pass


def compact(text):
    return re.sub(r'[\s.!?,。！？]', '', text)


COMMANDS = {
    'next': ('다음', '다음단계', '다음단계로', '다음단계로가줘', '다음단계알려줘'),
    'previous': ('이전단계', '이전단계로', '이전단계로가줘'),
    'repeat': ('다시말해줘', '다시설명해줘', '현재단계', '지금뭐해야해'),
    'details': ('자세히', '자세히알려줘', '자세히설명해줘'),
    'pause': ('일시정지', '잠깐멈춰', '잠깐멈춰줘'),
    'resume': ('다시시작', '다시시작해줘', '재개', '계속하자'),
    'end': ('대화종료', '대화끝내줘', '음성종료', '종료'),
    'complete': ('조리완료', '요리끝났어', '요리다했어'),
    'cancel_change': ('변경취소', '방금질문취소', '확인중인변경취소'),
}
NUMBER = r'(?:\d+(?:\.\d+)?|반|한|두|세|네)'
UNITS = r'(?:개|모|통|봉|팩|장|알|송이|줄기|쪽)'
QUANTITY = re.compile(rf'({NUMBER})\s*({UNITS})(?:\s*반)?')


def _quantity(text):
    matches = list(QUANTITY.finditer(text))
    if len(matches) != 1:
        return None
    match = matches[0]
    value, unit = match.group(1, 2)
    quantity = {'반': .5, '한': 1., '두': 2., '세': 3., '네': 4.}.get(value)
    if quantity is None:
        quantity = float(value)
    if match.group().strip().endswith('반'):
        quantity += .5
    # Mixed grams/counts, relative changes, alternatives and negation are not
    # absolute quantities. Do not silently discard a second number or condition.
    rest = text[:match.start()] + text[match.end():]
    if re.search(r'\d|그램|킬로|\bg\b|더|추가|정도|쯤|아니|말고|말아|안\s*쓸|말자|취소|또는|이나|거나|[~∼/\-]', rest):
        return None
    if not 0 <= quantity <= 1000000:
        return None
    return quantity, unit


def _absolute_quantity(text, target, *, pending=False):
    body = compact(text)
    if not pending:
        aliases = sorted((compact(alias) for alias in target['aliases']), key=len, reverse=True)
        alias = next((alias for alias in aliases if body.startswith(alias)), None)
        if not alias:
            return None
        body = re.sub(r'^[은는을를]', '', body[len(alias):])
    if not re.fullmatch(rf'{NUMBER}{UNITS}(?:반)?(?:만|으로|로)?'
                        r'(?:쓸게요?|쓸게|썼어|사용할게요?|사용할게|사용했어|사용해줘|사용|'
                        r'넣을게요?|넣을게|넣었어|넣어줘|변경해줘|요)?', body):
        return None
    return _quantity(body)


def advance(context, request, *, select_step=None):
    """Pure, replayable reducer. `context` is supplied by the authenticated API.

    State is an untrusted browser draft, not a confirmed server record. All
    later persistence must revalidate it under its own authenticated contract.
    """
    state = request.state.model_copy(deep=True) if request.state else DialogueState(
        cooking_session_id=context['session_id'], context_version=context['version'])
    if (state.cooking_session_id != context['session_id'] or
            state.context_version != context['version']):
        raise StaleDialogue('조리 내용이 변경되었습니다. 최신 내용을 확인하고 다시 시작해 주세요.')
    ingredients = {item['ingredient_id']: item for item in context['ingredients']}
    if any(item.ingredient_id not in ingredients for item in state.draft) or (
            state.pending_ingredient_id is not None and state.pending_ingredient_id not in ingredients):
        raise ValueError('Unknown draft ingredient')
    if any(item.quantity > 0 and item.ingredient_id in context['blocked_ids'] for item in state.draft):
        raise ValueError('Restricted draft ingredient')
    steps = context['steps']
    if state.step_index >= max(1, len(steps)):
        raise ValueError('Invalid step index')
    original_only = bool(state.draft) or context['recipe_changed']
    sources = []
    effect = 'none'
    intent = request.action
    answer = ''
    reason = None

    def step_reply(index, detailed=False):
        if not steps:
            return '이 메뉴에는 확인된 조리 순서가 아직 연결되지 않았어요. 화면에서 재료와 메뉴를 확인해 주세요.'
        sources.append({'step_index': index, 'text': steps[index], **context['source']})
        text = steps[index] if detailed else re.split(r'(?<=[.!?。])\s+', steps[index], maxsplit=2)[0]
        prefix = '변경 전 원본 조리법 참고 내용이에요. ' if original_only else ''
        return f'{prefix}{index + 1}단계, {text}'

    text = request.text.strip()
    if intent == 'utterance':
        normalized = compact(text)
        intent = next((key for key, values in COMMANDS.items() if normalized in values), 'question')

    if state.mode == 'ended':
        # Only a new explicit start with no previous state can reopen capture.
        answer = '대화가 종료되었어요. 화면의 음성 대화 시작을 눌러 주세요.'
    elif intent == 'end':
        state.mode = 'ended'
        state.pending_ingredient_id = None
        answer = '음성 대화를 종료했어요. 조리 변경 초안은 화면에서 확인할 수 있어요.'
    elif intent == 'pause':
        state.mode = 'paused'
        answer = '일시정지했어요. 다시 시작이라고 말하면 이어갈게요.'
    elif intent == 'resume':
        state.mode = 'listening'
        answer = '이어서 도와드릴게요. ' + step_reply(state.step_index)
    elif intent in {'silence', 'interrupt'}:
        pass  # No prompt, model call, step change, pause, or implicit completion.
    elif state.mode == 'paused':
        pass  # Continue listening for resume/end without processing cooking edits.
    elif intent == 'start':
        answer = step_reply(state.step_index)
    elif intent in {'next', 'previous', 'repeat', 'details'}:
        if steps:
            delta = 1 if intent == 'next' else -1 if intent == 'previous' else 0
            state.step_index = min(len(steps) - 1, max(0, state.step_index + delta))
        answer = step_reply(state.step_index, intent == 'details')
    elif intent == 'complete':
        effect = 'review_usage'
        answer = '실제 사용한 재료와 개수를 확인해 주세요. 확인 전에는 재고를 차감하거나 식사를 저장하지 않아요.'
    elif intent == 'cancel_change':
        state.pending_ingredient_id = None
        answer = '확인 중인 변경 요청을 취소했어요. 이미 반영한 초안은 화면에서 수정할 수 있어요.'
    else:
        mentioned = [item for item in ingredients.values() if any(
            compact(alias) in compact(text) for alias in item['aliases'] if alias)]
        target = mentioned[0] if len(mentioned) == 1 else None
        pending_reply = False
        change = bool(re.search(r'쓸|썼|사용|넣|빼|제외|줄|늘|바꿔', text))
        question_form = bool(re.search(
            r'[?？]|언제|어떻게|얼마|몇|될까|되나|돼|충분|맞아|맞을|안전|괜찮|넣어야|써야|알려|설명|방법|순서|왜|무엇|뭐|해야|할까', text))
        quantity = _quantity(text)
        if not target and not mentioned and state.pending_ingredient_id and quantity:
            target = ingredients[state.pending_ingredient_id]
            change = True
            pending_reply = True
        if re.search(r'대체|대신|바꿔', text):
            intent = 'substitute'
            reason = 'reviewed_substitution_unavailable'
            answer = '현재 연결된 검토·검증 완료 대체안이 없어요. 재료를 임의로 바꾸지 않을게요.'
        elif (change or quantity) and not question_form:
            intent = 'change_quantity'
            remove = bool(target and any(re.fullmatch(
                re.escape(compact(alias)) + r'[은는을를]?(?:빼줘|빼고|제외해줘|제외할게)', compact(text))
                for alias in target['aliases']))
            # Removing an ingredient is unit-independent; count zero remains
            # explicitly tagged as a draft removal, not a gram conversion.
            if target and remove and not quantity:
                quantity = (0., '개')
            elif target:
                quantity = _absolute_quantity(text, target, pending=pending_reply)
            if not target or len(mentioned) > 1:
                reason = 'ingredient_required'
                state.pending_ingredient_id = None
                answer = '변경할 재료를 하나씩 알려주세요.'
            elif not quantity:
                reason = 'absolute_count_required'
                state.pending_ingredient_id = target['ingredient_id']
                answer = f"{target['name']}를 최종적으로 몇 개 또는 몇 모 사용할지 단위와 함께 알려주세요."
            elif target['ingredient_id'] in context['blocked_ids'] and quantity[0] > 0:
                reason = 'allergy_or_constraint'
                state.pending_ingredient_id = None
                answer = '참여자의 알레르기 또는 식이 제한에 해당해 적용할 수 없어요. 재료와 성분을 확인해 주세요.'
            else:
                item = DraftQuantity(ingredient_id=target['ingredient_id'], quantity=quantity[0], unit=quantity[1])
                state.draft = [entry for entry in state.draft if entry.ingredient_id != item.ingredient_id] + [item]
                if len(state.draft) > 100:
                    raise ValueError('Too many draft ingredients')
                state.pending_ingredient_id = None
                effect = 'draft_updated'
                original_only = True
                answer = (f"{target['name']}를 조리 변경 초안에서 제외했어요." if item.quantity == 0 else
                          f"{target['name']} {item.quantity:g}{item.unit} 사용으로 조리 변경 초안에 반영했어요.")
                answer += ' 변경 후 영양정보는 반영 대기예요.'
        elif re.search(r'안전|먹어도|익었|상했|소비기한|알레르기', text):
            reason = 'safety_confirmation_required'
            answer = '음성만으로 섭취 안전을 확인할 수 없어요. 제품 표시와 알레르기 성분, 실제 조리 상태를 확인해 주세요.'
        elif original_only:
            reason = 'changed_recipe_requires_review'
            answer = '재료가 변경되어 원본 조리법을 그대로 적용할 수 있는지 확인이 필요해요. 화면에서 변경 내용과 원본을 함께 확인해 주세요.'
        else:
            # The optional local model may select source evidence only. It
            # cannot generate instructions, mutate state, or authorize actions.
            selected = select_step(text, steps) if select_step and steps else None
            if type(selected) is int and 0 <= selected < len(steps):
                answer = step_reply(selected)
            else:
                reason = 'question_not_grounded'
                answer = '확인된 조리법에서 질문의 답을 찾지 못했어요. 현재 단계 다시 설명 또는 자세히를 선택해 주세요.'

    ended = state.mode == 'ended'
    return {
        'request_id': request.request_id, 'intent': intent, 'answer': answer,
        'state': state.model_dump(), 'effect': effect, 'reason_code': reason,
        'requires_confirmation': reason is not None or effect == 'review_usage',
        'audio': {'stop_previous': request.action != 'silence',
                  'listen': not ended, 'resume_commands_only': state.mode == 'paused',
                  'speak': bool(answer)},
        'sources': sources,
        'instructions_status': context['instructions_status'],
        'nutrition_status': 'pending' if original_only else 'unchanged',
        'persisted': False,
    }
