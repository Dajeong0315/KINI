"""Read-only cooking help from handling notes, recorded changes and recipe steps."""
import re


# Packaged tofu handling, including disposal of the packing water.
# https://health.chosun.com/site/data/html_dir/2023/08/24/2023082402467.html
TOFU_RINSE = ('막 개봉한 포장 두부는 포장에 씻으라는 안내가 없으면 따로 헹구지 않아도 돼. '
              '포장수는 버리고, 제품에 적힌 조리 방법을 따라 줘.')
SAFETY = re.compile(r'알레르기|상했|상한|익었|먹어도|안전|기한|곰팡|쉰내|이상한냄새|냄새가이상|'
                    r'미끈|변색|실온|유통기간|개봉한지|어제|며칠|오래된|식중독|보관|살균|생으로|날것|부풀|상온|시큼')
RINSE = re.compile(r'씻|헹|행궈|세척|물로닦|바로써|그냥써|바로사용|그냥사용')


def _handling_tip(query, memory):
    """Short, general technique notes. Never authorize a substitution or consumption."""
    previous = next((turn.text for turn in reversed(memory.recent_turns) if turn.role == 'user'), '')
    if '두부' in query or ('두부' in previous and re.fullmatch(
            r'(?:그럼|그러면)?(?:그)?(?:포장수|충전수|포장안에?물|물기)(?:은|는|도|를)?.*', query)):
        if re.search(r'포장수|충전수|포장안에?물|들어있는물', query):
            return '두부 포장수는 버려 줘. 요리에 물이 필요하면 새 물을 써.'
        if RINSE.search(query):
            return TOFU_RINSE
        if re.search(r'물기|수분|바삭|눌어붙', query):
            return '두부를 부칠 때는 키친타월로 양면을 가볍게 눌러 물기를 닦아 줘. 세게 누르면 부서질 수 있어.'
        if re.search(r'부서|으깨|부스러', query):
            return '두부는 조금 두껍게 썰고, 뒤집을 땐 넓은 뒤집개로 밑면 전체를 받쳐 줘.'
    if re.search(r'너무짜|너무짠|짜졌|짠데|짜요|짠맛.*줄', query):
        if re.search(r'국물|찌개|국이|탕이|소스|육수', query):
            return '더 졸이면 짠맛이 강해져. 물이나 간하지 않은 육수를 조금씩 섞어 간을 조절해 봐.'
        return '간이 안 된 재료를 조금씩 더해 봐. 국물 요리라면 물을 조금씩 넣어 농도를 맞춰 줘.'
    if re.search(r'싱겁|싱거워|싱거운데', query):
        return '간은 마지막에 조금씩 맞춰 줘. 국물이 더 졸아들면 짠맛이 강해질 수 있어.'
    if re.search(r'소스|국물|양념', query):
        if re.search(r'묽|걸쭉하게|물처럼', query):
            return '뚜껑을 열고 약한 불에서 저어 가며 조금씩 졸여 봐. 농도가 진해지면 간도 세져.'
        if re.search(r'되직|뻑뻑|너무걸쭉', query):
            return '물을 조금씩 넣고 고루 저어 원하는 농도로 맞춰 봐.'
    return None


def _recipe_step(query, steps, items):
    """Prefer explicit step numbers and ingredient/action matches over a model call."""
    number = re.search(r'(\d{1,3})단계', query)
    if number:
        return int(number[1]) - 1
    actions = (
        (r'손질|썰|자르|잘라|다지|다져|깎', r'썰|썬|자르|잘라|다지|다져|다진|깎|채치|손질'),
        (r'씻|헹|세척', r'씻|헹|세척'),
        (r'넣|투입|추가', r'넣|섞|붓|부어|올려|추가'),
        (r'볶', r'볶'), (r'굽|구워', r'굽|구워|구운'), (r'끓', r'끓'),
    )
    action = next((pattern for cue, pattern in actions if re.search(cue, query)), None)
    detail = None
    if re.search(r'몇분|얼마나오래|몇초|몇시간|시간은', query):
        detail = r'\d+\s*(?:초|분|시간)'
    elif re.search(r'몇도|온도', query):
        detail = r'\d+\s*(?:도|℃|°)'
    elif re.search(r'불세기|불은|무슨불|어떤불|화력', query):
        detail = r'(?:약|중|센|강|중약|중강|약한|강한)\s*불'
    if not items and not detail:
        return None
    if not action and not detail and not re.search(r'언제|몇단계|순서', query):
        return None
    matches = []
    for index, step in enumerate(steps):
        if (action and not re.search(action, step)) or (detail and not re.search(detail, step)):
            continue
        if all(any(re.search(r'(?<!\w)' + re.escape(alias), step) for alias in item['aliases']) for item in items):
            matches.append(index)
    return matches[0] if len(matches) == 1 else None


def question_reply(text, context, capture, memory, hits, select_step):
    query = re.sub(r'[\s,.!?。！？]', '', text)
    if SAFETY.search(query):
        return '제품 성분과 실제 식품 상태를 확인해야 해. 음성만으로 안전하다고 판단하지 않을게.', 'safety_confirmation_required'
    if '중력분' in text and '박력분' in text:
        return '밀가루 종류를 바꾸면 식감과 형태가 달라질 수 있어. 지금 요리와 사용할 제품을 확인해야 해.', 'cooking_context_required'
    if re.search(r'대신|대체|바꿔도|바꾸면|교체', query):
        return '재료를 바꾸면 식감이나 조리 시간이 달라질 수 있어. 어떤 재료를 어떤 용도로 쓸지 알려 줘.', 'cooking_context_required'
    if re.search(r'재료.*뭐|어떤.*재료', text):
        names = [i['name'] for i in context.get('base_ingredients', context['ingredients'])]
        return '레시피의 기본 재료는 ' + ', '.join(names) + '이야. 변경 내용은 끝나면 함께 확인할게.', None

    items = {item['ingredient_id']: item for item in hits}
    changes = [change for change in capture.changes if change.ingredient_id in items]
    if len(changes) == 1 and re.search(r'넣었|추가했|기록했|썼|사용했', query):
        from .cooking_capture import review_rows
        rows = review_rows(capture, context)
        return '지금 기록은 ' + rows[capture.changes.index(changes[0])] + '이야.', None
    if any(change.operation == 'exclude' for change in changes):
        return '그 재료는 제외한 기록이 있어. 원래 조리 순서가 궁금하면 단계 번호를 알려 줘.', 'cooking_context_required'
    tip = _handling_tip(query, memory)
    if tip:
        return tip, None

    steps = context.get('steps') or []
    index = _recipe_step(query, steps, list(items.values()))
    if index is None and steps and select_step:
        index = select_step(text, steps)
    if type(index) is int and 0 <= index < len(steps):
        step = steps[index]
        if capture.changes or context.get('recipe_changed'):
            return f'변경 전 레시피 {index + 1}단계에는 이렇게 나와. {step}', None
        return step, None
    if not steps:
        return '이 메뉴에는 조리 단계가 연결되지 않았어. 재료 이름과 궁금한 손질 방법을 알려 줘.', 'question_not_grounded'
    if re.search(r'몇분|몇도|몇초|시간|온도|불세기', query):
        return '해당 조리 조건을 확인하지 못했어. 어떤 재료를 어떻게 조리하는 중이야?', 'question_not_grounded'
    if len(items) == 1:
        name = next(iter(items.values()))['name']
        return f'{name}에 관한 정확한 답을 찾지 못했어. 손질법이 궁금해, 아니면 넣는 순서가 궁금해?', 'question_not_grounded'
    return '레시피에서 답을 찾지 못했어. 궁금한 재료나 단계 번호를 알려 줄래?', 'question_not_grounded'
