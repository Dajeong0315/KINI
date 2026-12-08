from app.services.recipe_ingredient_display import recipe_ingredient_display
from app.services.unit_conversion import catalog_unit_rules, convert_quantity


def test_recipe_display_distinguishes_measured_estimated_and_incomplete_grams():
    items = [
        {'이름': '청주', '중량_g': 4, '추정': False},
        {'이름': '꿀', '중량_g': 10.5, '추정': True},
        {'이름': '물', '확인된_부분중량_g': 10},
        {'이름': '소금'},
    ]
    assert recipe_ingredient_display({'재료_g_표시': {'items': items}}) == (
        '청주 4g, 꿀 약 10.5g, 물 10g + 미확인 분량, 소금 분량 확인 필요'
    )
    assert recipe_ingredient_display({'재료원문': '소금 적당량'}) is None


def test_compact_rules_keep_input_unit_and_estimate_status():
    large = {'unit_name': '큰술', 'grams': 21, 'basis_quantity': 1, 'is_estimated': True}
    small = {'unit_name': '작은술', 'grams': 7, 'basis_quantity': 1, 'is_estimated': True}
    compact = {**large, 'source_payload': {'unit_rules': {'큰술': large, '작은술': small}}}
    assert list(catalog_unit_rules([compact], '큰술')) == [large]
    assert list(catalog_unit_rules([compact], '작은술')) == [small]
    assert list(catalog_unit_rules([compact], '컵')) == []
    legacy = {**small, 'source_payload': {}}
    assert list(catalog_unit_rules([legacy], '작은술')) == [legacy]


def test_catalog_conversion_requires_evidence_for_a_preparation_specific_rule(monkeypatch):
    monkeypatch.setenv('KINI_DB_CONTRACT', 'lg_kini_v2')
    rule = {'unit_name': '큰술', 'grams': 10.4, 'basis_quantity': 1, 'is_estimated': True,
            'source_payload': {'required_pattern': '다진'}}

    class Catalog:
        def execute(self, query, params):
            assert params == ('ingredient:garlic',)
            return self

        def fetchall(self):
            return [{**rule, 'source_payload': {'unit_rules': {'큰술': rule}}}]

    result = convert_quantity(Catalog(), 1, '큰술', 'ingredient:garlic')
    assert result['status'] == 'needs_confirmation'
    assert result['quantity_g'] is None
