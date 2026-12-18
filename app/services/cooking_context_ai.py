"""Loopback-only cooking dialogue. External spelling lookup takes public catalog names only."""
import json
import os
from pathlib import Path
import re
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, ValidationError
import requests

from .cooking_context import key
from .ollama_options import model_memory_options
from .ollama import configured_model


class PublicSpellings(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    spellings: list[str] = Field(max_length=6)


def public_spellings(catalog_name):
    """Generate variants from one public label. Never send the user's spelling or context."""
    if (os.getenv('KINI_B_AI_MODE') != 'real' or os.getenv('KINI_B_EXTERNAL_APPROVED') != '1'
            or os.getenv('KINI_RECOMMENDATION_DIALOGUE_PROVIDER') != 'openai'
            or not re.fullmatch('[가-힣]{3,16}', catalog_name)):
        return ()
    from .family_meals import inspect_payload
    from .ai.langchain_ranker import LangChainRanker
    from .ai.runtime_inspector import OllamaPrivacyInspector
    payload = {'ingredient': catalog_name}
    try:
        inspect_payload(payload, OllamaPrivacyInspector(timeout=2))
        result, _ = LangChainRanker()._invoke(
            payload, PublicSpellings,
            'For this public Korean ingredient label, list up to six common Korean misspellings '
            'or speech transcription variants of exactly the same food. Never include alternatives, '
            'subtypes, brands, related ingredients, or a more generic product. Return [] if uncertain.',
            timeout_seconds=4, max_output_tokens=256)
        return PublicSpellings.model_validate(result).spellings
    except (ValueError, KeyError, TypeError, RuntimeError, ImportError, OSError):
        # Privacy refusal, exhausted budget and network failures all require clarification.
        return ()


class Proposal(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    ingredient_ref: str = Field(pattern=r'^i\d{1,2}$')
    member_ref: str | None = Field(default=None, pattern=r'^p\d$')
    operation: Literal['set', 'add', 'exclude']
    quantity_text: str = Field(default='', max_length=40)
    correction_source_ref: str | None = Field(default=None, pattern=r'^i\d{1,2}$')


class Interpretation(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    intent: Literal['record', 'correct', 'cancel', 'question', 'unknown']
    changes: list[Proposal] = Field(default_factory=list, max_length=4)
    needs_clarification: bool = False


def evidence(text, context, state):
    from .cooking_capture import matched
    hits = matched(text, context['ingredients'])
    ids = [i['ingredient_id'] for i in hits]
    memory, capture = state.conversation_context, state.capture
    for target in [memory.pending_question, memory.last_target, *capture.changes]:
        if target and target.ingredient_id not in ids:
            ids.append(target.ingredient_id)
    catalog = {i['ingredient_id']: i for i in context['ingredients']}
    items = [catalog[i] for i in ids[:24]]
    ingredients = {f'i{n}': item for n, item in enumerate(items)}
    people = {f'p{n}': p for n, p in enumerate(context.get('participants', []))}
    to_ref = {i['ingredient_id']: ref for ref, i in ingredients.items()}
    to_member = {p['id']: ref for ref, p in people.items()}
    def target(t):
        return {'ingredient_ref': to_ref.get(t.ingredient_id), 'member_ref': to_member.get(t.member_id)} if t else None
    payload = {
        'utterance': text,
        'ingredients': [{'ref': ref, 'name': item['name'], 'aliases': item.get('aliases', [item['name']])[:4]} for ref, item in ingredients.items()],
        'participants': [{'ref': ref, 'names': p.get('aliases', [p['name']])[:4]} for ref, p in people.items()],
        'pending_question': {**target(memory.pending_question), 'kind': memory.pending_question.kind} if memory.pending_question else None,
        'last_target': target(memory.last_target),
        'draft': [{**target(c), 'operation': c.operation, 'quantity': c.quantity, 'unit': c.unit,
                   'planned': c.planned} for c in capture.changes if c.ingredient_id in to_ref][:24],
        'recent_turns': [t.model_dump() for t in memory.recent_turns[-6:]],
    }
    return payload, ingredients, people


def validate_proposal(parsed, text, context, state, ingredients, people):
    """No generated quantities, unmentioned IDs, commands or safety decisions."""
    from .cooking_capture import Change, matched, quantity, is_question, is_exclusion, ingredient_clause
    if parsed.needs_clarification or parsed.intent in {'unknown', 'question'}:
        return {'intent': parsed.intent, 'changes': [], 'remove': [], 'clarification': parsed.needs_clarification}
    if not parsed.changes:
        raise ValueError('Empty semantic change')
    if is_question(text):
        raise ValueError('Question cannot mutate capture')
    capture, memory = state.capture, state.conversation_context
    hits = matched(text, context['ingredients'])
    explicit_ids = {i['ingredient_id'] for i in hits}
    member_hits = {p['id'] for p in people.values() if any(a in text for a in p.get('aliases', [p['name']]))}
    original = {key(c): c for c in capture.changes}
    changes, remove = [], []
    for proposal in parsed.changes:
        item = ingredients[proposal.ingredient_ref]
        mid = people[proposal.member_ref]['id'] if proposal.member_ref is not None else None
        literal_target = item['ingredient_id'] in explicit_ids
        pointer = memory.pending_question or memory.last_target
        if not literal_target and (pointer is None or pointer.ingredient_id != item['ingredient_id'] or
                                   not re.search(r'그거|그건|아까|방금|이거|고쳐|정정|수정|더|추가', text)):
            raise ValueError('Ungrounded ingredient reference')
        if mid is not None and mid not in member_hits and not (not literal_target and pointer and pointer.member_id == mid):
            raise ValueError('Ungrounded family reference')
        if mid is None and (member_hits or re.search(r'엄마|아빠|아이|아기|가족.*것', text)):
            raise ValueError('Missing family target')
        clause = ingredient_clause(text, item, hits) if literal_target else text
        prior = original.get((item['ingredient_id'], mid))
        source = None
        if parsed.intent == 'cancel':
            if prior is None or not re.search(r'취소|지워|철회', text):
                raise ValueError('Cancellation needs an existing target')
            remove.append(key(prior))
            continue
        if parsed.intent == 'correct':
            retarget = bool(memory.last_target and member_hits and re.search(r'(?:것|꺼|에게|한테).*만', text))
            if not re.search(r'아니라|정정|고쳐|수정|잘못|말고|이라고\s*했는데|라고\s*말했는데', text) and not retarget:
                raise ValueError('Correction is not literal')
            old = ingredients[proposal.correction_source_ref] if proposal.correction_source_ref else item
            pointed = original.get(key(memory.last_target)) if memory.last_target and memory.last_target.ingredient_id == old['ingredient_id'] else None
            source = pointed if pointed and re.search(r'그거|그건|아까|방금', text) else original.get((old['ingredient_id'], mid))
            if source is None or (old['ingredient_id'] not in explicit_ids and
                                  not (memory.last_target and key(memory.last_target) == key(source))):
                raise ValueError('Unknown correction source')
            if prior is not None and key(source) != key(prior):
                raise ValueError('Correction would overwrite another target')
            if old['ingredient_id'] != item['ingredient_id'] and old['ingredient_id'] in explicit_ids:
                from .cooking_capture import QUANTITY_PATTERN
                old_clause = ingredient_clause(text, old, hits)
                if QUANTITY_PATTERN.search(old_clause) and quantity(old_clause) != (source.quantity, source.unit):
                    raise ValueError('Restated source amount does not match the recorded change')
            remove.append(key(source))
        elif proposal.correction_source_ref is not None:
            raise ValueError('Unexpected correction source')
        excluded = is_exclusion(clause)
        if (proposal.operation == 'exclude') != excluded:
            raise ValueError('Exclusion does not match source')
        if proposal.operation == 'add' and not re.search(r'더|추가', clause) and not (source and source.operation == 'add'):
            raise ValueError('Addition does not match source')
        if parsed.intent == 'record' and proposal.operation == 'set' and re.search(r'더|추가', clause):
            raise ValueError('Extra amount cannot replace an existing amount')
        if parsed.intent == 'record' and not re.search(r'넣|사용|쓸|썼|빼|뺐|뺄|제외|추가|더', clause):
            raise ValueError('Actual/planned use is not literal')
        n, unit = None, None
        if proposal.quantity_text:
            if excluded or proposal.quantity_text not in clause:
                raise ValueError('Quantity must be a literal span of its ingredient clause')
            n, unit = quantity(proposal.quantity_text)
            if n is None or (n, unit) != quantity(clause):
                raise ValueError('Ambiguous model quantity')
        elif source and not excluded:
            n, unit = source.quantity, source.unit
        operation = source.operation if source and proposal.operation == 'set' and not excluded else proposal.operation
        planned = bool(re.search(r'넣을게|쓸게|사용할게', clause)) or bool(source and source.planned)
        c = Change(ingredient_id=item['ingredient_id'], member_id=mid, operation=operation,
                   quantity=n, unit=unit, planned=planned)
        if re.search(r'대신|바꿔|바꾸|교체', clause):
            # A replacement needs a separately confirmed source; never infer it.
            c.replacement_source_unknown = True
        if not excluded and (item['ingredient_id'] in context.get('blocked_ids', []) or
                             (context.get('safety_check') and context['safety_check'](item))):
            return {'intent': 'unsafe', 'changes': [], 'remove': [], 'clarification': False}
        if prior and c.operation == prior.operation == 'add' and parsed.intent == 'record':
            c.quantity = prior.quantity + c.quantity if prior.quantity is not None and c.quantity is not None and prior.unit == c.unit else None
            c.unit = prior.unit if c.quantity is not None else None
        changes.append(c)
    if len({key(c) for c in changes}) != len(changes):
        raise ValueError('Duplicate semantic targets')
    if parsed.intent == 'record' and {c.ingredient_id for c in changes} != explicit_ids and explicit_ids:
        raise ValueError('Partial multi-ingredient proposal')
    return {'intent': parsed.intent, 'changes': changes, 'remove': remove, 'clarification': False}


def understand_capture(text, context, state):
    if os.getenv('KINI_COOKING_LOCAL_AI', '0') != '1':
        return None
    base = os.getenv('OLLAMA_BASE_URL', 'http://127.0.0.1:11434').rstrip('/')
    try:
        url = urlsplit(base)
        if (url.scheme != 'http' or url.hostname not in {'localhost', '127.0.0.1', '::1'} or
                url.username or url.password or url.path or url.query or url.fragment):
            return None
        payload, ingredients, people = evidence(text, context, state)
        if not ingredients:
            return None
        encoded = json.dumps(payload, ensure_ascii=False, separators=(',', ':'))
        # Reject oversized evidence instead of silently truncating any target.
        if len(encoded) > 4000:
            return None
        prompt = (Path(__file__).resolve().parents[1] / 'prompts' / 'cooking_context.md').read_text(encoding='utf-8')
        response = requests.post(base + '/api/chat', json={
            'model': configured_model(), 'stream': False, 'think': False,
            'format': Interpretation.model_json_schema(),
            'messages': [{'role': 'system', 'content': prompt}, {'role': 'user', 'content': encoded}],
            'options': model_memory_options({'temperature': 0, 'num_ctx': 4096, 'num_predict': 220})},
            timeout=(1, 6), allow_redirects=False, proxies={'http': '', 'https': '', 'all': ''})
        if response.status_code != 200:
            return None
        body = response.json()
        if body.get('done') is not True:
            return None
        content = body['message']['content']
        if not isinstance(content, str) or len(content) > 12000:
            return None
        parsed = Interpretation.model_validate_json(content)
        return validate_proposal(parsed, text, context, state, ingredients, people)
    except (requests.RequestException, ValidationError, ValueError, TypeError, KeyError, IndexError, AttributeError, OSError):
        return None
