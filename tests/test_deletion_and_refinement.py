from copy import deepcopy
from uuid import uuid4
import pytest

from app.services.recommendation_refinement import refine,fast_intent
from app.services.recommendation_context import missing_required
from app.services import private_deletion as deletion


def conditions(**changes):
    return {'household_id':1,'participant_ids':[1],'meal_type':'dinner',
            'cook_time_limit_minutes':30,**changes}


@pytest.mark.parametrize('text,expected',[('5분만 더 줄여줘',25),('시간을 십 분 늘려주세요',40),
                                         ('조리시간을 한 시간 더 늘려줘',90),
                                         ('원래 시간으로 돌려줘',45)])
def test_relative_and_original_times_are_proposals_without_model(text,expected):
    result=refine(conditions(),text,source_conditions=conditions(cook_time_limit_minutes=45))
    assert result['status']=='conditions_proposed'
    assert result['conditions']['cook_time_limit_minutes']==expected
    assert result.get('action')!='confirm'


def test_mixed_command_never_drops_unknown_clause_in_fast_path():
    assert fast_intent('5분 더 줄여줘 그리고 한식으로 해줘',conditions()) is None
    before=conditions()
    result=refine(before,'20분 이내에 한식으로',parser=lambda *_:{
        'clarification':'none','cook_time_limit_minutes':20,'unhandled_clauses':['한식으로']})
    assert result['status']=='clarification_required' and not result['changed_fields']
    assert result['conditions']['cook_time_limit_minutes']==30
    assert before==conditions()


def test_relative_time_underflow_preserves_conditions():
    result=refine(conditions(),'40분 줄여줘')
    assert result['status']=='clarification_required'
    assert result['conditions']['cook_time_limit_minutes']==30


def test_no_shopping_keeps_other_conditions():
    result=refine(conditions(required_ingredients=['두부'],purchase_allowed=True),'사지 말고 집에 있는 재료만으로 추천해줘')
    assert result['conditions']['purchase_allowed'] is False
    assert result['conditions']['required_ingredients']==['두부']


@pytest.mark.parametrize('text', [
    '부족한 재료 구매 가능 못해', '부족한 재료 구매 못 해', '재료를 구매할 수 없어요',
    '부족한 식재료는 구매 불가능', '구매 안 돼', '못 사', '구매하지 마',
])
def test_purchase_denial_is_a_complete_edit(text, monkeypatch):
    from app.services import recommendation_refinement as module
    monkeypatch.setattr(module, 'local_intent', lambda *_: pytest.fail('unnecessary model call'))
    result = refine(conditions(purchase_allowed=True, excluded_ingredients=['계란']), text)
    assert result['changed_fields'] == ['purchase_allowed']
    assert result['conditions']['purchase_allowed'] is False
    assert result['conditions']['excluded_ingredients'] == ['계란']


def test_exclusion_and_purchase_controls_accumulate_without_implicit_confirmation():
    from app.services.recommendation_refinement import pending_base
    original = conditions(required_ingredients=['달걀','콩'], featured_ingredients=['달걀'],
                          purchase_allowed=True, excluded_ingredients=['새우'])
    first = refine(original, '계란을 빼 줘')
    assert first['status'] == 'conditions_proposed'
    assert first['conditions']['required_ingredients'] == ['콩']
    assert first['conditions']['featured_ingredients'] == []
    assert first['conditions']['excluded_ingredients'] == ['새우','계란']
    second = refine(pending_base(original, first['conditions']), '부족한 재료 구매 가능 못해')
    assert not second['conditions']['purchase_allowed']
    assert second['conditions']['excluded_ingredients'] == ['새우','계란']
    combined = refine(original, '계란 빼고 부족한 재료 구매 못해')
    assert combined['conditions'] == second['conditions']
    assert refine(second['conditions'], '달걀 제외해 주세요')['changed_fields'] == []
    third = refine(second['conditions'], '부족한 재료 구매 가능해')
    assert third['conditions'] == first['conditions'] and third.get('action') != 'confirm'
    for phrase in ('구매 가능해?', '계란 빼고 구매 가능해?', '구매 못해 그리고 저염식으로 해 줘',
                   '부족한 재료 구매 불가능한 건 아니야', '계란 빼지 마'):
        assert fast_intent(phrase, original) is None


def test_requested_menu_suffix_does_not_become_part_of_recipe_name():
    result=refine(conditions(),'땅콩버터 볶음우동으로 추천해줘',parser=lambda *_:{
        'clarification':'none','desired_menu':'땅콩버터 볶음우동 메뉴로'})
    assert result['status']=='conditions_proposed'
    assert result['conditions']['desired_menu']=='땅콩버터 볶음우동'


def test_peanut_condition_recognizes_peanut_butter_without_general_substrings():
    assert missing_required(['땅콩'], ['땅콩버터'])==[]
    assert missing_required(['고추'], ['고추장'])==['고추']


def test_member_scrub_keeps_shared_ingredients_and_other_person():
    member=str(uuid4());other=str(uuid4())
    source={'participants':[member,other],'portions':[{'member_id':member,'name':'removed'},
            {'member_id':other,'quantity':2}],'by_person':{member:{'value':1},other:{'value':2}},
            'ingredients':[{'name':'두부','quantity':1,'unit':'모'}]}
    before=deepcopy(source);result=deletion.scrub_member(source,member)
    assert member not in str(result)
    assert result['portions']==[{'member_id':other,'quantity':2}]
    assert result['ingredients']==source['ingredients'] and source==before


def test_privilege_preflight_requires_every_privilege_not_any():
    checked=[]
    class DB:
        def execute(self,query,args):
            checked.append(args[-1])
            return type('Result',(),{'fetchone':lambda self:{'allowed':args[-1]=='SELECT'}})()
    with pytest.raises(deletion.DeletionError) as error:
        deletion.require_privilege(type('Repo',(),{'db':DB()})(),'meals','SELECT,DELETE')
    assert error.value.status==503 and checked==['SELECT','DELETE']
