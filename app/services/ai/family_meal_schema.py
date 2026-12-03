"""Schemas for proposals, never autonomous recipe or clinical changes."""
from typing import Literal,Union
from pydantic import Field,create_model
from .private_ranking import StrictModel


class AdjustmentAction(StrictModel):
    kind: Literal['increase_vegetables', 'increase_protein', 'adjust_portion',
                  'reduce_seasoning', 'limit_broth', 'dilute_taste', 'keep']
    ingredient_code: str | None = Field(pattern=r'^ingredient_[1-9][0-9]*$')
    ingredient_term: str | None = Field(min_length=1, max_length=80)
    delta_g: float | None = Field(ge=-500, le=500)
    portion_multiplier: float | None = Field(ge=0.25, le=2)
    reason_codes: list[Literal['goal', 'age_context', 'bmi_context', 'recorded_targets', 'preference']] = Field(min_length=1, max_length=5)


class PersonAdjustment(StrictModel):
    participant_code: str = Field(pattern=r'^person_[1-9][0-9]*$')
    actions: list[AdjustmentAction] = Field(min_length=1, max_length=3)


class FamilyAdjustments(StrictModel):
    adjustments: list[PersonAdjustment] = Field(min_length=1, max_length=8)


def family_adjustment_schema(payload):
    """Constrain each anonymous slot to facts actually supplied for that slot.

    Keep ordinary FamilyAdjustments as the canonical result/revalidation model.
    The upstream object requires every person exactly once and makes unsupported
    reasons, invented linked codes and invalid null/quantity combinations
    unrepresentable. No names or database identifiers enter this schema.
    """
    from ..recipe_combinations import parse_ingredients
    from ..family_meals import food_category, action_goal_codes
    meal=payload['meal'];linked=meal.get('ingredients',[])
    if not 1<=len(payload['participants'])<=8:raise ValueError('family_context_unavailable')
    terms=parse_ingredients(meal.get('ingredients_text','')).raw_terms
    variants={};slots={};max_actions=min(3,8//len(payload['participants']))
    for person in payload['participants']:
        reasons=tuple(code for code,present in (
            ('age_context',person.get('age_band') is not None),
            ('bmi_context',person.get('bmi_band') is not None),
            ('goal',bool(person.get('goal_codes'))),
            ('preference',bool(person.get('ingredient_preferences'))),
            ('recorded_targets',bool(person.get('daily_target_intervals')))) if present)
        if not reasons:raise ValueError('family_context_unavailable')
        preferences=person.get('ingredient_preferences',[])
        blocked_codes={e['ingredient_code'] for e in preferences if e.get('disliked') or e.get('restricted')}
        blocked_terms={e['ingredient_term'] for e in preferences if e.get('disliked') or e.get('restricted')}
        key=(reasons,tuple(person.get('goal_codes',[])),bool(person.get('daily_target_intervals')),repr(preferences))
        if key not in variants:
            suffix=str(len(variants));reason_type=list[Literal[reasons]]
            reason_field=Field(min_length=1,max_length=len(reasons))
            simple_kinds=tuple(['keep']+[k for k in ('limit_broth','dilute_taste')
                if action_goal_codes(k, person.get('goal_codes',[]))])
            simple=create_model('SimpleFamilyAction'+suffix,__base__=AdjustmentAction,
                kind=(Literal[simple_kinds],...),
                ingredient_code=(type(None),...),ingredient_term=(type(None),...),
                delta_g=(type(None),...),portion_multiplier=(type(None),...),
                reason_codes=(reason_type,reason_field))
            actions=[simple]
            for kind,category in (('increase_vegetables','vegetable'),('increase_protein','protein'),('reduce_seasoning','seasoning')):
                if not action_goal_codes(kind, person.get('goal_codes',[])):continue
                codes=tuple(e['ingredient_code'] for e in linked if e['category']==category and e['ingredient_code'] not in blocked_codes)
                allowed_terms=tuple(t for t in terms if food_category(t)==category and t not in blocked_terms)
                if linked and not codes:continue
                if not linked and not allowed_terms:continue
                numeric=bool(person.get('daily_target_intervals')) and bool(codes) and all(
                    e.get('numeric_change_supported',False) for e in linked if e['ingredient_code'] in codes)
                delta_type=float|None if numeric else type(None)
                delta_field=(Field(ge=-500,lt=0) if kind=='reduce_seasoning' else Field(gt=0,le=500)) if numeric else Field()
                action=create_model('IngredientFamilyAction'+suffix+kind,__base__=AdjustmentAction,
                    kind=(Literal[kind],...),
                    ingredient_code=(Literal[codes] if linked else type(None),...),
                    ingredient_term=(type(None) if linked else Literal[allowed_terms],...),
                    delta_g=(delta_type,delta_field),portion_multiplier=(type(None),...),
                    reason_codes=(reason_type,reason_field))
                actions.append(action)
            if person.get('daily_target_intervals') and linked and all(e.get('numeric_change_supported',False) for e in linked) and action_goal_codes('adjust_portion', person.get('goal_codes',[])):
                actions.append(create_model('PortionFamilyAction'+suffix,__base__=AdjustmentAction,
                    kind=(Literal['adjust_portion'],...),ingredient_code=(type(None),...),ingredient_term=(type(None),...),
                    delta_g=(type(None),...),portion_multiplier=(float,Field(ge=.25,lt=1)),
                    reason_codes=(reason_type,reason_field)))
            action_type=actions[0] if len(actions)==1 else Union[tuple(actions)]
            variants[key]=create_model('PersonFamilyActions'+suffix,__base__=StrictModel,
                actions=(list[action_type],Field(min_length=1,max_length=max_actions)))
        slots[person['participant_code']]=(variants[key],...)
    people=create_model('FamilyPersonSlots',__base__=StrictModel,**slots)
    return create_model('FamilyActionsByPerson',__base__=StrictModel,people=(people,...))


class DiscoveredSubstitute(StrictModel):
    source_term: str = Field(min_length=1, max_length=80)
    target_term: str = Field(min_length=1, max_length=80)
    catalog_search_terms: list[str] = Field(min_length=1, max_length=2)
    proposed_quantity_g: float | None = Field(gt=0, le=1000)
    evidence_codes: list[str] = Field(min_length=1, max_length=3)


class DiscoveredSubstitutes(StrictModel):
    candidates: list[DiscoveredSubstitute] = Field(max_length=3)


class SubstitutionSearchPlan(StrictModel):
    dish_term: str | None = Field(min_length=1, max_length=40)
    source_term: str = Field(min_length=1, max_length=80)
    culinary_role: Literal['noodle','protein','vegetable','grain','seasoning','other']
    retained_core_term: str | None = Field(default=None,min_length=1,max_length=80)
    candidate_search_term: str | None = Field(default=None,min_length=1,max_length=80)
