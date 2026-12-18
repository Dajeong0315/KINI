"""Member codebook choices and their JSONB representation."""
import json
from pathlib import Path


_FIELDS = json.loads((Path(__file__).resolve().parents[1] / 'config/codebooks/members.json').read_text(encoding='utf-8'))['fields']
LEVELS = ('spiciness', 'saltiness', 'sweetness')
OPTIONS = {key: {item['code'] for item in _FIELDS[f'preferences.{key}']['options']}
           for key in (*LEVELS, 'meal_styles')}


def taste_view(preferences):
    result = {}
    for key in LEVELS:
        value = preferences.get(key)
        result[key] = value if isinstance(value, str) and value in OPTIONS[key] else None
    styles = preferences.get('meal_styles')
    result['meal_styles'] = list(dict.fromkeys(
        code for code in (styles if isinstance(styles, list) else [])
        if isinstance(code, str) and code in OPTIONS['meal_styles']))
    return result


def take_taste_changes(data):
    changes = {key: data.pop(key) for key in OPTIONS if key in data}
    for key, value in changes.items():
        if key == 'meal_styles':
            if (not isinstance(value, list) or len(value) > len(OPTIONS[key])
                    or any(not isinstance(item, str) or item not in OPTIONS[key] for item in value)
                    or len(set(value)) != len(value)):
                raise ValueError('등록된 식사 스타일을 중복 없이 선택해 주세요.')
        elif value is not None and (not isinstance(value, str) or value not in OPTIONS[key]):
            raise ValueError('등록된 맛 취향을 선택해 주세요.')
    return changes
