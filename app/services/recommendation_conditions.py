"""Translate the reviewed compact JSON into the deployed request contract.

Authentication and participant scope remain in the HTTP model. No DB migration.
"""
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field
from .recipe_cuisine import Cuisine


def ingredient_key(name):
    """Equal names for menu conditions only, never a food or inventory ID."""
    from .recipe_combinations import canonical
    key = canonical(name)
    return '달걀' if key == '계란' else key


class Menu(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    name: str | None = Field(default=None, min_length=1, max_length=100)
    cuisine: Cuisine | None = None


class Priority(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    reason: Literal['user_priority', 'user_confirmed_storage_age']
    use_within_days: int | None = Field(default=None, ge=0, le=365)


class IngredientRule(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    ingredient_id: str | None = Field(default=None, min_length=1, max_length=128)
    name: str = Field(min_length=1, max_length=60, pattern=r'^[가-힣A-Za-z][가-힣A-Za-z ·()\-]*$')
    role: Literal['exclude', 'required', 'main', 'optional']
    priority: Priority | None = None


def compact_conditions(value):
    if not isinstance(value, dict):
        return value
    data = dict(value)

    def assign(key, normalized):
        if key in data and data[key] != normalized:
            raise ValueError('새 조건과 기존 조건이 충돌합니다: '+key)
        data[key] = normalized

    if 'menu' in data:
        menu = Menu.model_validate(data.pop('menu'))
        assign('desired_menu', menu.name)
        assign('cuisine', menu.cuisine)
    if 'target_recipe_id' in data:
        assign('inventory_recipe_external_id', data.pop('target_recipe_id'))
    if 'ingredient_rules' in data:
        raw = data.pop('ingredient_rules')
        if not isinstance(raw, list) or len(raw) > 20:
            raise ValueError('재료 조건은 배열로 20개 이내로 입력해 주세요.')
        rules = [IngredientRule.model_validate(rule) for rule in raw]
        from .recipe_combinations import canonical
        names = [canonical(rule.name) for rule in rules]
        if len(set(names)) != len(names):
            raise ValueError('재료 조건은 중복 없이 입력해 주세요.')
        if any(rule.role == 'exclude' and rule.priority is not None for rule in rules):
            raise ValueError('제외 재료에는 우선 활용을 지정할 수 없습니다.')
        assign('required_ingredients', [r.name for r in rules if r.role in {'required', 'main'}])
        assign('featured_ingredients', [r.name for r in rules if r.role == 'main'])
        assign('excluded_ingredients', [r.name for r in rules if r.role == 'exclude'])
        assign('ingredient_preferences', [r.model_dump(mode='json') for r in rules
               if r.role == 'optional' or r.priority is not None])
    return data


def ingredient_preference_score(names, rules):
    # Soft ordering only: optional or use-first must never become a hard filter.
    from .recipe_combinations import canonical
    names = {canonical(name) for name in names}
    score = 0.0
    for rule in rules:
        if canonical(rule['name']) not in names:
            continue
        priority = rule.get('priority')
        days = priority.get('use_within_days') if priority else None
        score += (2 + (1 / (1 + days) if days is not None else 0)) if priority else 1
    return score
