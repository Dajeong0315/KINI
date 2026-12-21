"""Read-only help grounded in the confirmed cooking plan and capture."""
import math
import re


SAFETY = re.compile(r'알레르기|상했|상한|익었|먹어도|안전|기한|곰팡|쉰내|이상한냄새|냄새가이상|'
                    r'미끈|변색|실온|유통기간|개봉한지|어제|며칠|오래된|식중독|보관|살균|생으로|날것|부풀|상온|시큼')
LIMIT = '현재 레시피에서 확인할 수 있는 내용만 안내할 수 있어.'
AMOUNT = re.compile(r'몇(?:그램|그람|g|kg|킬로그램|밀리리터|ml|개|쪽|큰술|작은술|스푼|컵|알|모|장)|'
                    r'얼만큼|얼마큼|얼마(?:나|씩|정도)?(?:넣|쓰|써|사용|들어|였|이었|이지|야|필요)|'
                    r'분량|사용량|재료량|중량|(?<!모)양(?:이|은|을)')
NEXT = re.compile(r'(?:그)?다음(?:에는|에|엔|은|이|으로)?(?:'
                  r'(?:조리)?(?:단계|스텝|순서|과정|재료)(?:가|는|이|를|로)?(?:뭐(?:야|지|였지|였어|예요|죠)?|'
                  r'무엇(?:이야|이지)?|알려(?:줘|주세요)|말해(?:줘|주세요)|가줘|넘어가(?:줘|주세요)?)?|'
                  r'(?:뭐|뭘|무엇)(?:야|지|였지|였어|예요|죠|해|하지|하면돼|해야(?:해|돼|하지)?|넣(?:지|어(?:야해|야돼)?))?|'
                  r'어떤재료(?:를|가)?(?:넣(?:지|어(?:야해|야돼)?)|필요해|들어가)|'
                  r'어떻게(?:해|하지|하면돼)|할일(?:이)?뭐(?:야|지|였지)|알려(?:줘|주세요)|요)?')

STEP_ACTIONS = (
    (r'볶', r'볶'), (r'굽|구워|구웠', r'굽|구워|구운'), (r'끓', r'끓'),
    (r'손질|썰|자르|잘라|잘랐|다지|다져|다졌|깎', r'썰|썬|자르|잘라|다지|다져|다진|깎|채치|손질'),
    (r'씻|헹|세척', r'씻|헹|세척'),
    (r'넣|투입|추가', r'넣|섞|붓|부어|올려|추가'),
    (r'섞|버무', r'섞|버무'), (r'삶|데치|데쳐|데쳤', r'삶|데치|데쳐|데친'),
)


def next_step_prefix(text):
    """Return any preceding completion phrase for a natural next-step question."""
    for match in re.finditer(r'(?:그\s*)?다음', text):
        tail = re.sub(r'[\s,.!?。！？]', '', text[match.start():])
        if NEXT.fullmatch(tail):
            return text[:match.start()].strip(' ,.!?。！？')
    return None


def _step_candidates(query, steps, items):
    number = re.search(r'(\d{1,3})단계', query)
    action = next((pattern for cue, pattern in STEP_ACTIONS if re.search(cue, query)), None)
    detail = None
    if re.search(r'몇분|얼마나오래|얼마나(?:볶|굽|끓|삶|데치)|몇초|몇시간|시간은', query):
        detail = r'\d+\s*(?:초|분|시간)'
    elif re.search(r'몇도|온도', query):
        detail = r'\d+\s*(?:도|℃|°)'
    elif re.search(r'불세기|불은|무슨불|어떤불|화력|뜨겁게|센불|약불|중불', query):
        detail = r'(?:약|중|센|강|중약|중강|약한|강한)\s*불|\d+\s*(?:도|℃|°)'
    if number and not action and not detail and not re.fullmatch(
            r'(?:조리)?\d{1,3}단계(?:는|가|이|를|까지)?(?:뭐(?:야|지|였지)?|알려(?:줘|주세요)|'
            r'말해(?:줘|주세요)|설명해(?:줘|주세요)|다했어|끝냈어|완료했어|마쳤어)?', query):
        return []
    if not number and not detail and not (items and (action or re.search(r'언제|몇단계|순서', query))):
        return []
    matches = []
    for index, step in enumerate(steps):
        if number and index != int(number[1]) - 1:
            continue
        if (action and not re.search(action, step)) or (detail and not re.search(detail, step)):
            continue
        if all(any(re.search(r'(?<!\w)' + re.escape(alias), step) for alias in item['aliases']) for item in items):
            matches.append(index)
    return matches


def _step_text(index, context, capture):
    prefix = '변경 전 레시피' if capture.changes or context.get('recipe_changed') else '레시피'
    return f"{prefix} {index + 1}단계야. {context['steps'][index]}"


def step_reply(context, capture, state, action, completed=None):
    if context.get('family_steps_differ'):
        return '가족별 조리 순서가 달라. 화면에서 해당 구성원의 조리 순서를 확인해 줘.', 'question_not_grounded'
    steps = context.get('steps') or []
    if not steps:
        return '확인된 조리 순서가 없어. 화면의 레시피를 확인해 줘.', 'question_not_grounded'
    current = state.step_index if completed is None else completed
    if not 0 <= current < len(steps):
        return '현재 조리 단계가 확실하지 않아. 화면의 조리 순서를 확인해 줘.', 'question_not_grounded'
    if action == 'next' and current == len(steps) - 1:
        state.step_index = current
        return '레시피의 마지막 단계야. 조리를 마쳤다면 조리 완료라고 말해 줘.', None
    delta = 1 if action == 'next' else -1 if action == 'previous' else 0
    state.step_index = max(0, current + delta)
    return _step_text(state.step_index, context, capture), None


def _amount_reply(context, hits):
    base = context.get('base_ingredients', context['ingredients'])
    if len(hits) != 1:
        return LIMIT + ' 분량이 궁금한 재료 이름을 하나씩 알려 줘.', 'question_not_grounded'
    item = hits[0]
    lines = [line for line in base if line['ingredient_id'] == item['ingredient_id']]
    if not lines:
        return LIMIT + ' 해당 재료는 현재 레시피에 없어.', 'question_not_grounded'
    quantities = [line.get('quantity_g') for line in lines]
    if any(type(value) not in (int, float) or not math.isfinite(value) or value < 0 for value in quantities):
        return f"{lines[0]['name']}의 분량은 레시피에 확인된 중량이 없어.", 'question_not_grounded'
    amount = sum(quantities)
    servings = context.get('planned_servings')
    basis = f'전체 {servings:g}인분' if servings else '전체'
    grams = '0.01g 미만' if 0 < amount < .01 else f'{amount:,.2f}'.rstrip('0').rstrip('.') + 'g'
    return f"조리 시작 때 확정한 레시피 {basis} 기준으로 {lines[0]['name']} {grams}이야.", None


def question_reply(text, context, capture, state, hits, select_step):
    query = re.sub(r'[\s,.!?。！？]', '', text).casefold()
    if SAFETY.search(query):
        return '제품 성분과 실제 식품 상태를 확인해야 해. 음성만으로 안전하다고 판단하지 않을게.', 'safety_confirmation_required'
    if re.search(r'대신|대체|바꿔도|바꾸면|교체', query):
        return LIMIT + ' 재료 대체는 조리안에서 확인해 줘.', 'cooking_context_required'
    if re.search(r'가격|얼마짜리|칼로리|열량|영양성분|효능|주식|날씨', query):
        return LIMIT, 'question_not_grounded'
    base = context.get('base_ingredients', context['ingredients'])
    items = {item['ingredient_id']: item for item in hits}
    changes = [change for change in capture.changes if change.ingredient_id in items]
    prefix = next_step_prefix(text)
    if len(changes) == 1 and re.search(r'넣었|추가했|기록했|썼|사용했', query) and prefix is None:
        from .cooking_capture import review_rows
        rows = review_rows(capture, context)
        return '지금 기록은 ' + rows[capture.changes.index(changes[0])] + '이야.', None

    completed_number = re.fullmatch(r'(?:조리)?(\d{1,3})단계(?:는|를|까지)?(?:다)?'
                                    r'(?:했어|했어요|끝냈어|끝냈어요|마쳤어|마쳤어요|완료했어|완료했어요)', query)
    if completed_number:
        return step_reply(context, capture, state, 'next', int(completed_number[1]) - 1)

    if prefix is not None:
        if not prefix or re.fullmatch(r'이제|그러면|그럼|자|지금', prefix.strip()):
            return step_reply(context, capture, state, 'next')
        if (not re.search(r'했어|했어요|았어|았어요|었어|었어요|끝냈|마쳤|완료', prefix)
                or re.search(r'아직|안\s*(?:했|넣|볶|썰)|못\s*(?:했|넣|볶|썰)|지\s*않', prefix)):
            return '어느 단계까지 마쳤는지 알려 줘.', 'question_not_grounded'
        if re.fullmatch(r'(?:지금|현재|이)\s*(?:조리\s*)?단계(?:는|를|까지)?\s*(?:다\s*)?'
                        r'(?:했어|했어요|끝냈어|끝냈어요|마쳤어|마쳤어요|완료했어|완료했어요)', prefix):
            return step_reply(context, capture, state, 'next')
        from .cooking_capture import matched, quantity
        if re.search(r'추가|더\s*넣|대신|교체|변경|제외|뺐|빼고', prefix) or quantity(prefix)[0] is not None:
            return '변경한 재료와 다음 단계 질문을 따로 말해 줘. 변경 내용을 먼저 확인할게.', 'cooking_context_required'
        completed_items = matched(prefix, context['ingredients'])
        if any(item['ingredient_id'] not in {line['ingredient_id'] for line in base} for item in completed_items):
            return LIMIT + ' 어느 조리 단계를 마쳤는지 알려 줘.', 'question_not_grounded'
        completed = _step_candidates(re.sub(r'\s', '', prefix), context.get('steps') or [], completed_items)
        if len(completed) == 1:
            return step_reply(context, capture, state, 'next', completed[0])
        return '어느 단계까지 마쳤는지 확실하지 않아. 마친 단계 번호를 알려 줘.', 'question_not_grounded'

    if re.search(r'재료(?:는|가|가또)?(?:뭐|무엇)|어떤재료(?:가|를)?(?:필요|들어|쓰|써)?', query):
        names = list(dict.fromkeys(i['name'] for i in base))
        return '레시피의 기본 재료는 ' + ', '.join(names) + '이야. 변경 내용은 끝나면 함께 확인할게.', None
    if AMOUNT.search(query) and not re.search(r'왜|추천|얼마나오래', query):
        return _amount_reply(context, hits)
    if any(change.operation == 'exclude' for change in changes):
        return '그 재료는 제외한 기록이 있어. 원래 조리 순서가 궁금하면 단계 번호를 알려 줘.', 'cooking_context_required'
    if context.get('family_steps_differ'):
        return step_reply(context, capture, state, 'repeat')
    if any(iid not in {line['ingredient_id'] for line in base} for iid in items):
        return LIMIT + ' 현재 레시피의 재료나 단계 번호를 알려 줘.', 'question_not_grounded'
    steps = context.get('steps') or []
    if not steps:
        return LIMIT + ' 이 메뉴에는 확인된 조리 단계가 없어.', 'question_not_grounded'
    candidates = [] if re.search(r'왜|추천|너무짜|너무짠|싱겁|묽은데|되직한데', query) else _step_candidates(query, steps, list(items.values()))
    index = candidates[0] if len(candidates) == 1 else None
    if len(candidates) > 1 and select_step:
        selected = select_step(text, steps)
        if type(selected) is int and selected in candidates:
            index = selected
    if index is not None:
        return _step_text(index, context, capture), None
    return LIMIT + ' 궁금한 재료나 조리 단계 번호를 알려 줘.', 'question_not_grounded'
