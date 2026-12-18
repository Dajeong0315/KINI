"""Bounded, untrusted, page-local dialogue memory. Never part of saved capture."""
import re
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

Identifier = Annotated[str, Field(min_length=1, max_length=160)] | int


class Target(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    ingredient_id: Identifier
    member_id: Identifier | None = None


class PendingQuestion(Target):
    kind: Literal['quantity', 'member', 'replacement_source']


class RecentTurn(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    role: Literal['user', 'assistant']
    text: str = Field(min_length=1, max_length=500)


class CookingContext(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    pending_question: PendingQuestion | None = None
    last_target: Target | None = None
    recent_turns: list[RecentTurn] = Field(default_factory=list, max_length=6)
    quantity_skipped: list[Target] = Field(default_factory=list, max_length=100)


def key(value):
    return value.ingredient_id, value.member_id


# Each group denotes one food, never a replacement for a different product.
# A spelling that exists independently in the catalog always keeps its own ID.
_FOOD_NAMES = (
    ('달걀', '계란'),
    ('소시지', '소세지', '쏘세지', '쏘시지'),
    ('비엔나소시지', '비엔나소세지', '비엔나 소시지', '비엔나 소세지'),
    ('프랑크소시지', '프랑크소세지', '프랑크 소시지', '프랑크 소세지',
     '후랑크소시지', '후랑크소세지', '후랑크 소시지', '후랑크 소세지'),
    ('닭가슴살소시지', '닭가슴살소세지', '닭가슴살 소시지', '닭가슴살 소세지',
     '닭 가슴살 소시지', '닭 가슴살 소세지'),
    ('감자전분', '감자 전분', '감자전분가루', '감자 전분가루', '감자 전분 가루'),
    ('올리브유', '올리브오일', '올리브 오일', '올리브기름', '올리브 기름'),
    ('마요네즈', '마요네스', '마요내즈'),
    ('케첩', '케찹'),
    ('브로콜리', '브로컬리'),
    ('돈가스', '돈까스'),
    ('돈가스소스', '돈까스소스', '돈가스 소스', '돈까스 소스'),
    ('카레가루', '카레 가루', '카레분말', '카레 분말'),
)


def aliases(context):
    """Only reviewed equivalent names; do not merge distinct catalog records."""
    names = {i['name'] for i in context['ingredients']}
    additions = {}
    for group in _FOOD_NAMES:
        registered = names.intersection(group)
        if len(registered) == 1:
            additions[next(iter(registered))] = group
    recipe = {i['ingredient_id']: i['name'] for i in context.get('base_ingredients', [])}
    result = []
    for item in context['ingredients']:
        row = {**item, 'aliases': list(item.get('aliases', [item['name']]))}
        # Prefer the current recipe when equal label spans compete.
        label = recipe.get(item['ingredient_id'])
        if label and label not in names and label.replace(' ', '') == item['name'].replace(' ', ''):
            row['aliases'].append(label)
        for alternate in additions.get(item['name'], ()):
            if alternate not in names and alternate not in row['aliases']:
                row['aliases'].append(alternate)
        result.append(row)
    if recipe:
        result.sort(key=lambda item: item['ingredient_id'] not in recipe)
    return {**context, 'ingredients': result}


def nearby_ingredients(word, ingredients):
    """Shortlist public spellings locally. Similarity alone never changes a draft."""
    def close(name):
        if len(name) != len(word) or not re.fullmatch('[가-힣]+', name):
            return False
        diff = [(a, b) for a, b in zip(name, word) if a != b]
        if len(diff) != 1:
            return False
        # Hangul syllables have an initial, a vowel and a final consonant.
        # Only one of the three may differ, e.g. 파프리카 / 파프리커.
        a, b = (ord(c) - 0xAC00 for c in diff[0])
        return sum((a // 588 != b // 588, a // 28 % 21 != b // 28 % 21, a % 28 != b % 28)) == 1

    return [item for item in ingredients if close(item['name'])]


def validate_memory(memory, context, capture):
    ingredients = {i['ingredient_id'] for i in context['ingredients']}
    members = {p['id'] for p in context.get('participants', [])}
    targets = [*memory.quantity_skipped, memory.pending_question, memory.last_target]
    for target in filter(None, targets):
        if target.ingredient_id not in ingredients or (target.member_id is not None and target.member_id not in members):
            raise ValueError('Unknown dialogue memory target')
    # Browser drafts are editable. Drop outdated pointers after screen edits.
    existing = {key(c) for c in capture.changes}
    if memory.pending_question and key(memory.pending_question) not in existing:
        memory.pending_question = None
    if memory.pending_question:
        c = next(c for c in capture.changes if key(c) == key(memory.pending_question))
        kind = memory.pending_question.kind
        if ((kind == 'quantity' and (c.quantity is not None or c.operation == 'exclude')) or
                (kind == 'member' and not c.target_unknown) or
                (kind == 'replacement_source' and not c.replacement_source_unknown)):
            memory.pending_question = None
    if memory.last_target and key(memory.last_target) not in existing:
        memory.last_target = None
    memory.quantity_skipped = [t for t in memory.quantity_skipped if key(t) in existing]


def next_question(capture, memory, context):
    ingredients = {i['ingredient_id']: i['name'] for i in context['ingredients']}
    people = {p['id']: p['name'] for p in context.get('participants', [])}
    skipped = {key(t) for t in memory.quantity_skipped}
    for change in capture.changes:
        name = ingredients[change.ingredient_id]
        target = f"{people[change.member_id]}의 " if change.member_id is not None else ''
        kind = ('member' if change.target_unknown else 'replacement_source' if change.replacement_source_unknown else
                'quantity' if change.operation != 'exclude' and change.quantity is None and key(change) not in skipped else None)
        if kind:
            memory.pending_question = PendingQuestion(kind=kind, ingredient_id=change.ingredient_id, member_id=change.member_id)
            if kind == 'member':
                return f'{name} 변경은 누구에게 적용할까? 가족 이름을 알려 줘.'
            if kind == 'replacement_source':
                return f'{name}으로 바꾼 원래 재료가 뭐야?'
            return f'{target}{name}은 얼마나 사용했어? 모르면 양 미상으로 남길 수 있어.'
    memory.pending_question = None
    return ''


def track_missing_quantity(capture, memory, changed):
    """During cooking only the just-recorded, unambiguous change can take a bare amount."""
    memory.pending_question = None
    missing = [c for c in capture.changes if c.operation != 'exclude' and c.quantity is None]
    if len(missing) != 1 or missing[0] not in changed or capture.unresolved_ingredient:
        return
    change = missing[0]
    if change.target_unknown or change.replacement_source_unknown or key(change) in {key(t) for t in memory.quantity_skipped}:
        return
    memory.pending_question = PendingQuestion(kind='quantity', ingredient_id=change.ingredient_id,
                                              member_id=change.member_id)


def remember(memory, request, answer):
    if request.action == 'utterance':
        memory.recent_turns.append(RecentTurn(role='user', text=request.text.strip()[:500]))
    if answer:
        memory.recent_turns.append(RecentTurn(role='assistant', text=answer[:500]))
    memory.recent_turns = memory.recent_turns[-6:]


def resolve_followup(text, capture, memory, context):
    """Resolve only explicit pending answers or uniquely pointed corrections."""
    from .cooking_capture import matched, quantity, is_question, QUANTITY_PATTERN, UNITLESS_REPLY
    if is_question(text):
        return None
    compact = re.sub(r'[\s,.!?。！？]', '', text)
    pending = memory.pending_question
    target = pending or memory.last_target
    change = next((c for c in capture.changes if target and key(c) == key(target)), None)
    if change is None:
        return None
    explicit = matched(text, context['ingredients'])
    if pending and pending.kind == 'replacement_source':
        allowed = {i['ingredient_id'] for i in context.get('base_ingredients', context['ingredients'])}
        if len(explicit) == 1 and explicit[0]['ingredient_id'] in allowed and explicit[0]['ingredient_id'] != change.ingredient_id:
            remainder = text
            for alias in explicit[0].get('aliases', [explicit[0]['name']]):
                remainder = remainder.replace(alias, '')
            remainder = re.sub(r'[\s,.!?。！？]', '', remainder)
            if re.fullmatch(r'(?:이야|야|이었어|였어|이에요|예요|으로|로|대신)?', remainder):
                change.replacement_source_id = explicit[0]['ingredient_id']
                change.replacement_source_unknown = False
                memory.pending_question = None
                return '고쳤어.'
        return None
    if explicit and (len(explicit) != 1 or explicit[0]['ingredient_id'] != change.ingredient_id):
        return None
    # A uniquely named participant can retarget the immediately preceding record.
    # No quantity, replacement or other ingredient may be hidden in this shortcut.
    # Observed ASR 껏 is accepted only in this full phrase with a named selected
    # participant and unique last target; never normalize arbitrary input globally.
    people = [p for p in context.get('participants', []) if any(a in text for a in p.get('aliases', [p['name']]))]
    if (not explicit and len(people) == 1 and memory.last_target and key(change) == key(memory.last_target)
            and (pending is None or pending.kind == 'quantity') and change.operation != 'exclude'
            and not change.replacement_source_unknown and change.replacement_source_id is None):
        person = people[0]
        names = '(?:' + '|'.join(re.escape(a) for a in person.get('aliases', [person['name']])) + ')'
        phrase = re.fullmatch(r'\s*(?:아까\s*)?(?:그거|그건)\s*' + names
            + r'\s*(?:것은|꺼는|거는|것만|것에만)\s*(?P<amount>' + QUANTITY_PATTERN.pattern
            + r')(?:으로|로)?\s*(?:수정해줘|정정해줘|고쳐줘)\s*[.!]?\s*', text, re.I)
        if phrase:
            amount, unit = quantity(phrase['amount'])
            if amount is not None:
                new_key = change.ingredient_id, person['id']
                if any(key(c) == new_key and c is not change for c in capture.changes):
                    return '그 가족의 같은 재료 기록이 이미 있어. 화면에서 확인해 줘.'
                old_key = key(change)
                change.member_id, change.quantity, change.unit = person['id'], amount, unit
                change.target_unknown = False
                memory.quantity_skipped = [t for t in memory.quantity_skipped if key(t) != old_key]
                memory.last_target = Target(ingredient_id=change.ingredient_id, member_id=change.member_id)
                memory.pending_question = None
                return '고쳤어.'
    surface = re.sub(r'[,，.!?。！？:：]', '', text)
    if not explicit and memory.last_target and change.operation != 'exclude' and (pending is None or key(pending) == key(memory.last_target)) and re.search(r'그거|그건', text) and not QUANTITY_PATTERN.search(text):
        if len(people) == 1 and re.fullmatch(r'(?:아까\s*)?(?:그거(?:는|를)?|그건)\s*'+re.escape(people[0]['name'])+r'\s*(?:것|껏|꺼|거)(?:에)?만\s*넣(?:은\s*거야|었어)\s*', surface):
            new_key = change.ingredient_id, people[0]['id']
            if any(key(c) == new_key and c is not change for c in capture.changes):
                return '그 가족의 같은 재료 기록이 이미 있어. 화면에서 확인해 줘.'
            change.member_id = people[0]['id']
            memory.last_target = Target(ingredient_id=change.ingredient_id, member_id=change.member_id)
            memory.pending_question = None
            return '고쳤어.'
    # "60g 넣었어" can finish the pending entry. A new ingredient, "더",
    # or a second amount must still go through normal intent handling.
    if (pending and pending.kind == 'quantity' and not explicit and not capture.unresolved_ingredient
            and re.fullmatch(QUANTITY_PATTERN.pattern + r'\s*(?:을|를)?\s*(?:넣었|썼|사용했|추가했)(?:어요?|습니다)?[.!。！]*', text, re.I)):
        amount, unit = quantity(text)
        if amount is not None:
            change.quantity, change.unit = amount, unit
            memory.pending_question = None
            return '알았어.'
    # An explicit use sentence is handled by the main reducer.
    if re.search(r'넣|썼|쓸|사용|빼|뺐|뺄|제외|대신|바꿔|추가|더', text):
        return None
    if pending and pending.kind == 'member':
        people = [p for p in context.get('participants', []) if any(a in text for a in p.get('aliases', [p['name']]))]
        if len(people) == 1:
            remainder = text
            for alias in people[0].get('aliases', [people[0]['name']]):
                remainder = remainder.replace(alias, '')
            remainder = re.sub(r'[\s,.!?。！？]', '', remainder)
            if not re.fullmatch(r'(?:꺼|것|꺼야|것이야|이야|야|에게|에게만|것에만|한테|한테만|이요|요)?', remainder):
                return None
            new_key = change.ingredient_id, people[0]['id']
            if any(key(c) == new_key and c is not change for c in capture.changes):
                return '같은 가족의 변경 기록이 이미 있어. 화면에서 확인해 줘.'
            change.member_id, change.target_unknown = people[0]['id'], False
            memory.last_target = Target(ingredient_id=change.ingredient_id, member_id=change.member_id)
            memory.pending_question = None
            return '고쳤어.'
        return None
    # An explicit total replaces the extra amount; a bare correction without
    # "total" keeps its existing basis. Only the unique most recent target is
    # eligible, and another pending question must never redirect this answer.
    total_surface = text
    for item in explicit:
        for alias in sorted(item.get('aliases', [item['name']]), key=len, reverse=True):
            total_surface = total_surface.replace(alias, '')
    total_surface = re.sub(r'[\s,.!?。！？]', '', QUANTITY_PATTERN.sub('', total_surface))
    if (change.operation != 'exclude' and memory.last_target and key(change) == key(memory.last_target)
            and (pending is None or pending.kind == 'quantity')
            and re.fullmatch(r'(?:아니(?:요)?(?:그게아니라)?)?(?:그거|그건|아까거|방금거)?(?:은|는|을|를)?총(?:으로|로)?(?:이야|야|이에요|예요|요|고쳐|고쳐줘|정정해|정정해줘|수정해줘)?', total_surface)):
        n, unit = quantity(text)
        if n is not None:
            change.operation, change.quantity, change.unit = 'set', n, unit
            memory.quantity_skipped = [t for t in memory.quantity_skipped if key(t) != key(change)]
            memory.pending_question = None
            return '총사용량으로 고쳤어.'
    if memory.last_target and re.fullmatch(r'(?:그거|그건|방금것|방금기록|그기록)(?:은|을)?(?:취소해|취소해줘|지워|지워줘)', compact):
        capture.changes = [c for c in capture.changes if c is not change]
        memory.last_target = memory.pending_question = None
        return '그 변경 기록을 지웠어.'
    if pending and pending.kind == 'quantity' and re.fullmatch(r'(?:양은)?(?:모르겠어|모르겠어요|잘몰라|몰라|양미상)(?:요)?', compact):
        if key(change) not in {key(t) for t in memory.quantity_skipped}:
            memory.quantity_skipped.append(Target(ingredient_id=change.ingredient_id, member_id=change.member_id))
        memory.pending_question = None
        return '양 미상으로 남길게. 영향받는 계산은 반영 대기야.'
    n, unit = quantity(text)
    if n is None:
        return '양을 숫자와 단위로 알려 줘. 예를 들면 3g이나 한 작은술이야. 모르면 모르겠어라고 말해 줘.' if pending and pending.kind == 'quantity' and UNITLESS_REPLY.fullmatch(compact) else None
    remainder = text
    for item in explicit:
        for alias in item.get('aliases', [item['name']]):
            remainder = remainder.replace(alias, '')
    remainder = QUANTITY_PATTERN.sub('', remainder)
    remainder = re.sub(r'[\s,.!?。！？]', '', remainder)
    if not re.fullmatch(r'(?:그거|그건|아까거|방금거)?(?:은|는|을|를)?(?:으로|로)?(?:고쳐|고쳐줘|정정해|정정해줘|수정해줘|야|이야|요|이요|이에요|예요|이라고|입니다)?', remainder):
        return None
    if pending is None and not re.search(r'그거|그건|아까거|방금거|고쳐|정정|수정', text):
        return None
    change.quantity, change.unit = n, unit
    memory.quantity_skipped = [t for t in memory.quantity_skipped if key(t) != key(change)]
    memory.last_target = Target(ingredient_id=change.ingredient_id, member_id=change.member_id)
    memory.pending_question = None
    return '고쳤어.' if re.search(r'고쳐|정정|수정', text) else '알았어.'
