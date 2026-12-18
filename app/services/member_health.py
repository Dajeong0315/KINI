"""Validate the household member's declared conditions against the member codebook."""
import json
from pathlib import Path


_BOOK = Path(__file__).resolve().parents[1] / 'config' / 'codebooks' / 'members.json'
_OPTIONS = json.loads(_BOOK.read_text(encoding='utf-8'))['fields']['health_conditions[].condition_code']['options']
CONDITION_LABELS = {option['code']: option['label'] for option in _OPTIONS}


def validated_conditions(status, items):
    if status not in ('unknown', 'none', 'declared') or not isinstance(items, list) or len(items) > 32:
        raise ValueError('건강 상태와 선택 항목을 확인해 주세요.')
    if (status == 'declared') != bool(items):
        raise ValueError('건강 상태와 선택 항목이 일치하지 않아요.')
    result, seen = [], set()
    for item in items:
        if not isinstance(item, dict) or item.keys() - {'condition_code', 'condition_name', 'other_text'}:
            raise ValueError('건강 상태 항목을 확인해 주세요.')
        code = item.get('condition_code')
        if not isinstance(code, str) or code not in CONDITION_LABELS:
            raise ValueError('등록된 건강 상태 코드를 선택해 주세요.')
        label, text = CONDITION_LABELS[code], item.get('other_text')
        if item.get('condition_name', label) != label:
            raise ValueError('건강 상태 코드와 이름이 일치하지 않아요.')
        if code == 'other':
            if not isinstance(text, str) or not 1 <= len(text.strip()) <= 100 or '\x00' in text:
                raise ValueError('기타 건강 상태를 확인해 주세요.')
            text = text.strip()
        elif text is not None:
            raise ValueError('직접 입력한 내용은 기타 항목에만 저장할 수 있어요.')
        if (code, text) in seen:
            raise ValueError('중복된 건강 상태가 있어요.')
        seen.add((code, text))
        result.append({'condition_code': code, 'condition_name': label, 'other_text': text})
    return result
