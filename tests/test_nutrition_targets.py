import pytest

from app.services.nutrition_targets import effective_targets, macronutrient_ranges, profile_goals


@pytest.mark.parametrize('sex, height, weight, activity, expected', [
    ('male', 175, 70, 'sedentary', 2338.8),
    ('male', 175, 70, 'low_active', 2565.18),
    ('male', 175, 70, 'active', 2853.3),
    ('male', 175, 70, 'very_active', 3326.64),
    ('female', 160, 55, 'sedentary', 1754.0),
    ('female', 160, 55, 'low_active', 1955.168),
    ('female', 160, 55, 'active', 2206.628),
    ('female', 160, 55, 'very_active', 2508.38),
])
def test_adult_equation_uses_sex_specific_activity_factor(sex, height, weight, activity, expected):
    targets, sources = effective_targets({
        'reference_sex': sex, 'age': 40, 'height_cm': height, 'weight_kg': weight, 'activity_level': activity,
    }, ())
    assert targets['energy_kcal'] == pytest.approx(expected)
    assert targets['protein_g'] == (65 if sex == 'male' else 50)
    assert targets['sodium_mg'] == 2300
    assert sources == {'energy_kcal': 'kdri_formula', 'protein_g': 'kdri_table', 'sodium_mg': 'kdri_table'}


@pytest.mark.parametrize('age, sex, height, expected', [
    (2, 'female', 100, {}),
    (3, 'female', 100, {'energy_kcal': 1400, 'protein_g': 25, 'sodium_mg': 1500}),
    (18, 'male', 175, {'energy_kcal': 2700, 'protein_g': 65, 'sodium_mg': 2300}),
    (19, 'male', None, {'energy_kcal': 2600, 'protein_g': 65, 'sodium_mg': 2300}),
    (65, 'female', 1.60, {'energy_kcal': 1600, 'protein_g': 50, 'sodium_mg': 1900}),
    (75, 'female', None, {'energy_kcal': 1500, 'protein_g': 50, 'sodium_mg': 1800}),
    (19, None, 175, {}),
])
def test_reference_fallback_respects_age_and_required_inputs(age, sex, height, expected):
    targets, sources = effective_targets({
        'reference_sex': sex, 'age': age, 'height_cm': height, 'weight_kg': 70, 'activity_level': 'active',
    }, ())
    assert targets == expected
    assert sources == dict.fromkeys(expected, 'kdri_table')


def test_macronutrient_ranges_follow_the_effective_energy_goal():
    profile = {'age': 39, 'reference_sex': None,
               'targets': {'energy_kcal': 1800, 'protein_g': 60},
               'target_sources': {'energy_kcal': 'demo', 'protein_g': 'demo'}}
    assert macronutrient_ranges(profile) == {
        'carbohydrate_g': {'min': 225, 'max': 292.5},
        'protein_g': {'min': 60, 'max': 90},
        'fat_g': {'min': 30, 'max': 60},
    }
    profile.update(reference_sex='female', targets={'energy_kcal': 1000, 'fat_g': 40},
                   target_sources={'energy_kcal': 'configured', 'fat_g': 'configured'})
    assert macronutrient_ranges(profile) == {'carbohydrate_g': {'min': 130, 'max': 162.5}}
    profile['targets']['energy_kcal'] = 700
    assert macronutrient_ranges(profile) == {}


@pytest.mark.parametrize('energy, source, expected', [
    (1900, 'kdri_table', {'min': 50, 'max': 95}),
    (2400, 'kdri_table', {'min': 60, 'max': 120}),
    (900, 'kdri_table', None),
    (2400, 'configured', None),
])
def test_protein_planning_range_respects_reference_and_saved_targets(energy, source, expected):
    assert macronutrient_ranges({
        'age': 39, 'reference_sex': 'female',
        'targets': {'energy_kcal': energy, 'protein_g': 50},
        'target_sources': {'energy_kcal': 'configured', 'protein_g': source},
    }).get('protein_g') == expected


@pytest.mark.parametrize('age, sex, targets, sources', [
    (2, None, {'energy_kcal': 1100}, {'energy_kcal': 'demo'}),
    (30, None, {'energy_kcal': 1800}, {'energy_kcal': 'configured'}),
    (30, 'female', {}, {}),
])
def test_macronutrient_ranges_require_an_applicable_energy_goal(age, sex, targets, sources):
    assert macronutrient_ranges({
        'age': age, 'reference_sex': sex, 'targets': targets, 'target_sources': sources,
    }) == {}


def test_lg_kini_goals_follow_profile_changes_and_preserve_configured_goal():
    profile = {
        'reference_sex': 'male', 'age': 40, 'height_cm': 175, 'weight_kg': 70,
        'activity_level': 'sedentary', 'targets': {'fiber_g': 22},
        'target_sources': {'fiber_g': 'configured'},
    }
    before = profile_goals(profile)
    after = profile_goals({**profile, 'activity_level': 'active'})

    assert before['targets']['energy_kcal'] == pytest.approx(2338.8)
    assert after['targets']['energy_kcal'] == pytest.approx(2853.3)
    assert after['target_ranges']['carbohydrate_g']['max'] > before['target_ranges']['carbohydrate_g']['max']
    assert after['target_ranges']['fat_g']['max'] > before['target_ranges']['fat_g']['max']
    assert after['targets']['fiber_g'] == 22
    assert profile['targets'] == {'fiber_g': 22}
