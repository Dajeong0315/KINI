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

# Qualitative cues describe what to observe; they do not determine food safety
# or supply a new measured amount, heat setting, or cooking time.
OBSERVATION_GUIDES = {
    '자작': '팬을 살짝 기울였을 때 바닥에 얕게 수분이 모이고 재료 전체가 물에 잠기지 않는 정도야. 재료의 종류와 양에 따라 수분량은 달라질 수 있어.',
    '노릇': '표면에 옅은 황금빛이 생기고 가장자리부터 색이 변하는 정도를 봐 줘. 짙게 타는 색이 되기 전의 색 변화가 기준이야.',
    '숨이죽': '채소의 부피가 줄고 한결 부드러워져 주걱으로 섞기 쉬워진 정도를 확인해 줘.',
    '투명': '재료의 불투명한 흰 부분이 줄어들고 가장자리에서 반투명한 부분이 늘어나는지 확인해 줘.',
    '걸쭉': '주걱으로 저었을 때 자국이 잠깐 남고 액체가 물처럼 빠르게 흩어지지 않는 정도를 확인해 줘.',
    '촉촉': '표면에 수분감이 남아 있고 바짝 마른 상태가 되는지 살펴봐 줘. 재료의 종류에 따라 모습은 달라질 수 있어.',
    '부드럽': '주걱으로 가볍게 눌렀을 때 쉽게 움직이거나 휘어지는지 확인해 줘. 재료 특성에 따라 기준은 달라질 수 있어.',
}
OBSERVATION_QUESTION = re.compile(r'기준|어느정도|어떤정도|어디까지|어떤상태|무슨뜻|무슨의미|무슨말|뜻이|의미|'
                                  r'어떻게|어떤방법|방법|얼마나(?:나오|나와|볶|굽|끓|삶|데치)|물이얼마나|눈으로|색깔|색이|질감|농도|언제까지|왜|이유|쉽게|자세히|초보|비유|예를들')
EXACT_CONDITION = re.compile(r'몇분|몇초|몇시간|몇도|온도|불세기|불은|무슨불|어떤불|화력|시간은|얼마나오래')
TIME_QUESTION = re.compile(r'몇분|몇초|몇시간|시간은|얼마나오래|얼마나(?:볶|굽|끓|삶|데치)')
FOLLOWUP = re.compile(r'(?:더|좀|조금|다시|한번더|그러면|그럼)?(?:쉽게|간단하게|쉽고간단하게|자세히|자세하게|구체적으로|'
                      r'초보자도이해할수있게|초보자눈높이로|처음하는사람도알수있게|예를들어서?|예시로|비유해서)'
                      r'(?:예를들어서?|예시로|비유해서)?(?:설명해(?:줘|주세요)|'
                      r'알려(?:줘|주세요)|말해(?:줘|주세요)|설명|말해|얘기해(?:줘|주세요)|줘|주세요)?|'
                      r'다시설명해(?:줘|주세요)|(?:그게|이게)?무슨말(?:이야|이지|이야요)|(?:잘)?이해가안(?:돼|돼요)|'
                      r'(?:그럼|그러면)?(?:왜|왜그렇게|왜그래야)(?:해|돼|해야해|해야돼|하지|하는거야|하는거지|하는거예요)?|'
                      r'이유(?:가|는)?뭐(?:야|지)|그(?:정도|게|말)(?:가)?어느정도(?:야|지)?|'
                      r'(?:그럼|그러면)?어떻게(?:하면|해야)(?:돼|해|하지)?')
PLAIN_GUIDES = {
    '자작': '팬 바닥에 물이 살짝 고여 있고 재료는 물 밖으로 보이는 정도야. 국처럼 물에 잠긴 모습보다 물기가 적어.',
    '노릇': '표면이 옅은 황금색으로 바뀌기 시작한 모습이야. 진한 갈색이나 탄 색이 되는 상태와 구분해 줘.',
    '걸쭉': '주걱을 지나간 자리에 흔적이 잠깐 남는 정도야. 물처럼 곧바로 자리가 메워지는 모습보다 농도가 있어.',
}
REASON_GUIDES = {
    '자작': '조리 중 바닥에 수분이 얕게 모인 상태를 확인하기 위한 기준이야. 바닥이 바짝 마르거나 재료가 물에 잠기는 상태와 구분할 수 있어.',
    '노릇': '표면의 색 변화를 보고 굽거나 볶는 과정이 얼마나 진행됐는지 가늠하려는 기준이야.',
    '숨이죽': '채소의 부피가 줄고 부드러워져 다른 재료와 섞기 쉬워졌는지 판단하려는 기준이야.',
    '투명': '재료의 겉모습 변화를 보고 조리가 진행된 정도를 가늠하려는 기준이야.',
    '걸쭉': '소스가 재료에 잘 묻을 수 있는 농도인지 확인하려는 기준이야.',
    '촉촉': '재료 표면에 수분감이 남아 있는지 확인하려는 기준이야.',
    '부드럽': '재료가 주걱으로 다루기 편한 질감으로 바뀌었는지 판단하려는 기준이야.',
}


def explanation_followup(text):
    query = re.sub(r'[\s,.!?。！？]', '', text)
    if FOLLOWUP.fullmatch(query):
        return True
    # Korean speech recognition may distort the trailing "예를 들어 줘".
    # A clear request to simplify or elaborate still remains a question.
    return bool(re.match(r'^(?:(?:더|좀|조금|다시|한번더)?(?:쉽게|간단하게|자세히|자세하게|구체적으로)|'
                         r'(?:그럼|그러면)?(?:왜그렇게|왜그래야)|예를들어)', query)
                and not re.search(r'넣었어|추가했어|뺐어|썼어|사용했어', query))


def recipe_help_context(state, steps):
    """Recover the last recipe explanation's stage, using only current server steps as facts."""
    memory = state.conversation_context
    if not memory or not memory.recent_turns:
        return None, None
    turns = memory.recent_turns
    last = turns[-1]
    if last.role != 'assistant':
        return None, None
    match = (re.match(r'(?:변경 전 )?레시피 (\d{1,3})단계(?:야\.|의 조리 기준)', last.text)
             or re.search(r'(?:변경 전 )?레시피 (\d{1,3})단계 기준이야\.$', last.text))
    if not match or not 0 <= int(match[1]) - 1 < len(steps):
        return None, None
    previous = {'answer': last.text[:220]}
    if len(turns) >= 2 and turns[-2].role == 'user':
        previous['question'] = turns[-2].text[:150]
    return int(match[1]) - 1, previous


def _explanation_style(query):
    if re.search(r'예를들|예시|비유|이[를을]들어|일을들어', query):
        return 'example'
    if re.search(r'쉽게|초보|이해가안|무슨말|처음하는|간단하게', query):
        return 'simple'
    if re.search(r'왜|이유', query):
        return 'reason'
    if re.search(r'자세히|구체적으로', query):
        return 'detail'
    if re.search(r'기준|어느정도|어떤상태|확인|얼마나|몇분|언제까지|눈으로', query):
        return 'observation'
    if re.search(r'어떻게|어떤방법|방법', query):
        return 'method'
    return 'meaning'


def _direct_guide_question(query, cue):
    """A plain question about a known recipe expression, with no extra condition."""
    return bool(re.fullmatch(
        re.escape(cue) + r'(?:하게|한|해지는|해질|할|해진|었다는게|었다는|이|가)?'
        r'(?:나오는|나올때|되는|때의|때)?(?:이|가|은|는|의)?'
        r'(?:기준|무슨뜻|뜻|의미|어느정도|어떤상태)?(?:이|가|은|는)?'
        r'(?:뭐야|뭐지|뭔지|야|지|인지|알려줘|설명해줘|알려주세요|설명해주세요)?', query))


def _guide_covers_question(query, cue, style, guide, items, use_previous, previous):
    """Reuse the reviewed answer only when it fully covers an explicit intent."""
    if not cue or not guide or items:
        return False
    if not use_previous:
        return style in {'observation', 'meaning'} and _direct_guide_question(query, cue)
    if style in {'simple', 'example'}:
        covers_style = cue in PLAIN_GUIDES
    else:
        covers_style = style == 'reason' and cue in REASON_GUIDES
    direct_followup = FOLLOWUP.fullmatch(query) or re.fullmatch(
        r'(?:더|좀|조금)?쉽게(?:예를|일을|이를)들어(?:줘|져|주세요)?', query)
    return bool(covers_style and direct_followup
                and not AMOUNT.search(query) and not TIME_QUESTION.search(query)
                and not re.search(r'\d|새재료|넣|추가|교체|대신|불세기', query)
                and (not previous or guide not in previous.get('answer', '')))


def _observation_terms(text):
    """Find a short literal phrase from a question about an unfamiliar term."""
    ignored = ('어느', '어떤', '정도', '기준', '무슨', '뜻', '의미', '방법', '어떻', '알려', '설명', '말해',
               '뭐', '지금', '현재', '이단계', '단계', '레시피', '조리', '요리', '얼마', '해야', '되면',
               '되는', '그정도', '그게', '이게', '왜', '까지', '이때', '그때', '눈으로')
    return {word[:2] for word in re.findall(r'[가-힣]{2,}', text)
            if not word.startswith(ignored)}


def _interpretive_step(text, query, steps, items, state):
    """Locate a recipe step before interpreting a qualitative expression."""
    keys = [key for key in OBSERVATION_GUIDES if key in query]
    if not keys and not OBSERVATION_QUESTION.search(query) and not TIME_QUESTION.search(query):
        return None, None
    number = re.search(r'(\d{1,3})단계', query)
    normalized_steps = [re.sub(r'\s', '', step) for step in steps]
    if keys:
        candidates = [index for index, step in enumerate(normalized_steps) if any(key in step for key in keys)]
    else:
        candidates = _step_candidates(query, steps, items)
        if not candidates and number and not items and 0 <= int(number[1]) - 1 < len(steps):
            candidates = [int(number[1]) - 1]
        if not candidates and not items:
            action = next((pattern for cue, pattern in STEP_ACTIONS if re.search(cue, query)), None)
            if action:
                candidates = [index for index, step in enumerate(steps) if re.search(action, step)]
        if not candidates:
            terms = _observation_terms(text)
            candidates = [index for index, step in enumerate(normalized_steps)
                          if any(term in step for term in terms)]
        if not candidates and 0 <= state.step_index < len(steps):
            current = normalized_steps[state.step_index]
            refers_to_current = re.search(r'지금|현재|이단계|그정도|어느정도|어떤상태|기준', query)
            if refers_to_current and (any(key in current for key in OBSERVATION_GUIDES) or re.search(r'지금|현재|이단계', query)):
                candidates = [state.step_index]
    if number:
        candidates = [index for index in candidates if index == int(number[1]) - 1]
    index = candidates[0] if len(candidates) == 1 else state.step_index if state.step_index in candidates else None
    if index is None:
        return None, None
    cue = next((key for key in OBSERVATION_GUIDES if key in normalized_steps[index] and (not keys or key in keys)), None)
    return index, OBSERVATION_GUIDES.get(cue)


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


def question_reply(text, context, capture, state, hits, select_step, explain_step=None):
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
    if (AMOUNT.search(query) and not re.search(r'왜|추천|얼마나오래', query)
            and not any(key in query for key in OBSERVATION_GUIDES)):
        return _amount_reply(context, hits)
    if any(change.operation == 'exclude' for change in changes):
        return '그 재료는 제외한 기록이 있어. 원래 조리 순서가 궁금하면 단계 번호를 알려 줘.', 'cooking_context_required'
    if context.get('family_steps_differ'):
        return step_reply(context, capture, state, 'repeat')
    steps = context.get('steps') or []
    if not steps:
        return LIMIT + ' 이 메뉴에는 확인된 조리 단계가 없어.', 'question_not_grounded'
    # Interpretation is read-only, and must refer to an identifiable recipe
    # step. Exact quantities and step navigation have already been handled.
    exact = EXACT_CONDITION.search(query)
    missing_time = bool(TIME_QUESTION.search(query) and not _step_candidates(query, steps, list(items.values())))
    if (not exact or missing_time) and not re.search(r'추천|너무짜|너무짠|싱겁|묽은데|되직한데', query):
        previous_index, previous = recipe_help_context(state, steps)
        style = _explanation_style(query)
        if previous_index is None and explanation_followup(text):
            return '어떤 조리 표현이나 단계가 궁금한지 알려 줘. 쉽게 설명할게.', 'question_not_grounded'
        use_previous = previous_index is not None and (explanation_followup(text) or (missing_time and not items))
        if use_previous and items and any(not any(alias in steps[previous_index] for alias in item['aliases'])
                                          for item in items.values()):
            use_previous = False
        if use_previous:
            index = previous_index
            cue = next((key for key in OBSERVATION_GUIDES if key in re.sub(r'\s', '', steps[index])), None)
            guide = OBSERVATION_GUIDES.get(cue)
        else:
            index, guide = _interpretive_step(text, query, steps, list(items.values()), state)
        if index is not None:
            base_ids = {line['ingredient_id'] for line in base}
            if all(iid in base_ids or any(alias in steps[index] for alias in item['aliases'])
                   for iid, item in items.items()):
                reason_guide = None
                cue = next((key for key, value in OBSERVATION_GUIDES.items() if guide == value), None)
                if style in {'simple', 'example'}:
                    guide = PLAIN_GUIDES.get(cue, guide)
                elif style == 'reason':
                    reason_guide = REASON_GUIDES.get(cue)
                    guide = reason_guide or guide
                covered = _guide_covers_question(query, cue, style, guide, items, use_previous, previous)
                answer = None
                if explain_step and not covered:
                    answer = explain_step(text, steps[index], guide, style, previous if use_previous else None)
                if answer or guide:
                    prefix = '변경 전 레시피' if capture.changes or context.get('recipe_changed') else '레시피'
                    time_note = '정확한 시간은 레시피에서 확인되지 않아. ' if missing_time else ''
                    reason_note = ''
                    if not answer and style == 'reason':
                        reason_note = ('일반적인 조리 목적은 이래. ' if reason_guide else
                                       '레시피에 이유가 명시되어 있지 않아. 확인 기준을 설명할게. ')
                    response = f'{time_note}{reason_note}{answer or guide}'.strip()
                    if not response.endswith(('.', '!', '?', '。', '！', '？')):
                        response += '.'
                    return f'{response} {prefix} {index + 1}단계 기준이야.', None
    if any(iid not in {line['ingredient_id'] for line in base} for iid in items):
        return LIMIT + ' 현재 레시피의 재료나 단계 번호를 알려 줘.', 'question_not_grounded'
    candidates = [] if re.search(r'왜|추천|너무짜|너무짠|싱겁|묽은데|되직한데', query) else _step_candidates(query, steps, list(items.values()))
    index = candidates[0] if len(candidates) == 1 else None
    if len(candidates) > 1 and select_step:
        selected = select_step(text, steps)
        if type(selected) is int and selected in candidates:
            index = selected
    if index is not None:
        return _step_text(index, context, capture), None
    return LIMIT + ' 궁금한 재료나 조리 단계 번호를 알려 줘.', 'question_not_grounded'
