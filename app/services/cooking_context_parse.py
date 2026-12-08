"""Conservative multi-ingredient clauses; ambiguous context stays with the selector."""
import re


def simple_compound(text, context, capture):
    from .cooking_capture import Change, matched, ingredient_clause, quantity, is_exclusion
    from .cooking_context import key
    hits = matched(text, context['ingredients'])
    if (not 2 <= len(hits) <= 4 or len({i['ingredient_id'] for i in hits}) != len(hits)
            or re.search(r'아니|말고|대신|바꿔|바꾸|교체|정정|변경|그거|그건|아까|방금|것|꺼|엄마|아빠|아이|아기', text)
            or any(p['name'] in text for p in context.get('participants', []))):
        return None
    changes = []
    for item in hits:
        clause = ingredient_clause(text, item, hits)
        if not re.search(r'넣|썼|쓸|사용|추가|제외|뺐|뺄', clause):
            return None
        excluded = is_exclusion(clause)
        n, unit = quantity(clause)
        if not excluded and n is None:
            return None
        op = 'exclude' if excluded else 'add' if re.search(r'더|추가', clause) else 'set'
        c = Change(ingredient_id=item['ingredient_id'],operation=op,quantity=None if excluded else n,
                   unit=None if excluded else unit,planned=bool(re.search(r'넣을게|쓸게|사용할게',clause)))
        prior = next((x for x in capture.changes if key(x)==key(c)),None)
        if prior and prior.operation == c.operation == 'add':
            c.quantity = prior.quantity+c.quantity if prior.quantity is not None and c.quantity is not None and prior.unit==c.unit else None
            c.unit = unit if c.quantity is not None else None
        changes.append(c)
    return changes
