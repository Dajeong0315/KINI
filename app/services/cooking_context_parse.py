"""Conservative multi-ingredient clauses; ambiguous context stays with the selector."""
import re


def simple_compound(text, context, capture):
    from .cooking_capture import Change, matched, ingredient_clause, quantity, is_exclusion, QUANTITY_PATTERN
    from .cooking_context import key
    # A leading time adverb does not make explicitly named clauses ambiguous.
    # Deictic references elsewhere still require the context selector.
    original = text
    text = re.sub(r'^\s*아까\s+', '', text, count=1)
    hits = matched(text, context['ingredients'])
    if text != original and hits:
        first_name = '|'.join(re.escape(a) for a in hits[0].get('aliases', [hits[0]['name']]))
        if not re.match(r'\s*(?:' + first_name + ')', text):
            return None
    if (not 2 <= len(hits) <= 4 or len({i['ingredient_id'] for i in hits}) != len(hits)
            or re.search(r'아니|말고|대신|바꿔|바꾸|교체|정정|변경|그거|그건|아까|방금|것|꺼|엄마|아빠|아이|아기', text)
            or any(p['name'] in text for p in context.get('participants', []))):
        return None
    # A single final verb may govern a plain list of explicitly weighed foods.
    shared = re.fullmatch(r'(?:넣었어|넣었어요|사용했어|사용했어요|추가했어|추가했어요|추가해\s*줘|추가해\s*주세요|추가)[.!。！]*',
                          QUANTITY_PATTERN.split(ingredient_clause(text, hits[-1], hits))[-1].strip())
    changes = []
    for item in hits:
        clause = ingredient_clause(text, item, hits)
        if not re.search(r'넣|썼|쓸|사용|추가|제외|뺐|뺄', clause):
            names = '|'.join(re.escape(a) for a in item.get('aliases', [item['name']]))
            if not shared or not re.fullmatch(r'(?:' + names + r')\s*' + QUANTITY_PATTERN.pattern
                                               + r'\s*(?:랑|이랑|와|과|,|하고|그리고)\s*', clause, re.I):
                return None
            clause += shared[0]
        excluded = is_exclusion(clause)
        n, unit = quantity(clause)
        if not excluded and n is None:
            return None
        op = 'exclude' if excluded else 'add' if re.search(r'더|추가', clause) else 'set'
        c = Change(ingredient_id=item['ingredient_id'],operation=op,quantity=None if excluded else n,
                   unit=None if excluded else unit,planned=bool(re.search(r'넣을게|쓸게|사용할게',clause)))
        prior = next((x for x in capture.changes if key(x)==key(c)),None)
        if prior and prior.operation in {'add','set'} and c.operation == 'add':
            c.operation = prior.operation
            c.quantity = prior.quantity+c.quantity if prior.quantity is not None and c.quantity is not None and prior.unit==c.unit else None
            c.unit = unit if c.quantity is not None else None
        changes.append(c)
    return changes


def explicit_restatement(text, context, capture):
    """Correct two explicit ingredients only when the old amount matches.

    This shortcut has no implicit person, quantity, substitution or removal.
    Other formulations stay with the bounded selector and confirmation path.
    """
    from .cooking_capture import Change, matched, quantity, QUANTITY_PATTERN
    hits = matched(text, context['ingredients'])
    if len(hits) != 2 or hits[0]['ingredient_id'] == hits[1]['ingredient_id']:
        return None
    old, new = hits
    def names(item):
        return '(?:' + '|'.join(re.escape(a) for a in sorted(item.get('aliases', [item['name']]), key=len, reverse=True)) + ')'
    q = QUANTITY_PATTERN.pattern
    phrase = re.fullmatch(
        r'\s*(?:아까\s*)?' + names(old) + r'(?:은|는|을|를)?\s*(?P<old_amount>' + q + r')'
        r'\s*(?:이라고|라고)\s*했는데\s*' + names(new) + r'(?:은|는|을|를)?\s*(?P<new_amount>' + q + r')'
        r'\s*(?P<use>추가한|넣은|사용한)\s*거야\s*[.!]?\s*', text, re.I)
    if not phrase:
        return None
    source = next((c for c in capture.changes if c.ingredient_id == old['ingredient_id'] and c.member_id is None), None)
    if (source is None or source.operation == 'exclude' or source.target_unknown
            or source.replacement_source_unknown or source.replacement_source_id is not None
            or any(c.ingredient_id == new['ingredient_id'] and c.member_id is None for c in capture.changes)):
        return None
    if quantity(phrase['old_amount']) != (source.quantity, source.unit):
        return None
    amount, unit = quantity(phrase['new_amount'])
    if amount is None:
        return None
    return source, Change(ingredient_id=new['ingredient_id'], quantity=amount, unit=unit,
        operation='add' if phrase['use'] == '추가한' else 'set', planned=source.planned)
