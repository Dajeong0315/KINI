from copy import deepcopy
import json
import re
from uuid import uuid4

import pytest

from app.services.catalog_identities import CatalogIdentityMap, catalog_id, release_id
from app.services.public_catalog import cache_key
from tests.test_supabase_catalog import catalog_db


@pytest.mark.parametrize('value', ['RL000001', str(uuid4())])
def test_release_cache_identity_keeps_source_version_and_kind_boundaries(value):
    key = cache_key('mfds_recipe', value, 7, 'recipe', 'natural-1')
    assert f':{value}:cv7:recipe:natural-1' in key
    assert key != cache_key('mfds_recipe', value, 8, 'recipe', 'natural-1')
    assert key != cache_key('10000recipe', value, 7, 'recipe', 'natural-1')


@pytest.mark.parametrize('value', ['EV000001', 'R000001', 'RL1', 'RL000001x', None, True])
def test_release_namespace_remains_strict(value):
    with pytest.raises((ValueError, TypeError)):
        release_id(value)


def test_exact_ref_mapping_preserves_raw_source_approval_and_nonidentity_facts():
    old = str(uuid4())
    recipe = f'recipe:{old}:legacy-1'
    mapping = CatalogIdentityMap(releases={old: 'RL000001'}, recipes={recipe: 'R000001'})
    value = {'release_id': old, 'recipe_ref': {'id': recipe, 'release_id': old},
        'dish_reference': recipe,
        'candidate_key': 'catalog:' + recipe,
        'excluded_catalog_recipe_ids': [recipe, '10000recipe:12345'],
        'name': recipe, 'nutrition': {'energy_kcal': 12.5, 'fiber_g': None},
        'source_payload': {'release_id': old}, 'payload_json': {'recipe_id': recipe},
        'plan': {'variant_ref': {'id': recipe, 'release_id': old}, 'hash': 'a' * 64},
        'original_ingredient': {'details': {'release_id': old}}, 'payload_sha256': 'b' * 64}
    before = deepcopy(value)
    result = mapping.structured(value)
    assert value == before
    assert result['release_id'] == 'RL000001'
    assert result['recipe_ref'] == {'id': 'R000001', 'release_id': 'RL000001'}
    assert result['dish_reference'] == 'R000001'
    assert result['candidate_key'] == 'catalog:R000001'
    assert result['excluded_catalog_recipe_ids'] == ['R000001', '10000recipe:12345']
    for key in ('name', 'nutrition', 'source_payload', 'payload_json', 'plan', 'original_ingredient', 'payload_sha256'):
        assert result[key] == before[key]
    assert mapping.canonical('missing-recipe', 'recipe') == 'missing-recipe'


@pytest.mark.parametrize('options', [
    lambda a, b: {'releases': {a: 'RL000001', b: 'RL000001'}},
    lambda a, b: {'releases': {a: 'EV000001'}},
    lambda a, b: {'recipes': {'10000recipe:12345': 'R000001'}},
    lambda a, b: {'evidence': {'EV000001': 'EV000002'}},
])
def test_mapping_rejects_collisions_cross_namespace_and_natural_key_reissue(options):
    with pytest.raises(ValueError):
        CatalogIdentityMap(**options(str(uuid4()), str(uuid4())))


def test_candidate_and_nonce_namespaces_are_not_catalog_release_ids():
    with pytest.raises(ValueError):
        catalog_id('RC000001', 'release')


def test_archived_recipe_donor_changes_only_its_exact_release_segment():
    old, missing = str(uuid4()), str(uuid4())
    ref = f'recipe:{old}:retired-123'
    mapped = f'recipe:{old}:current-123'
    m = CatalogIdentityMap(releases={old: 'RL000001'}, recipes={mapped: 'R000001'})
    original = {'dish_reference': ref, 'recipe_ref': {'id': mapped},
        'candidate_key': 'catalog:' + ref, 'excluded_recipe_ids': [ref],
        'name': ref, 'plan': {'dish_reference': ref},
        'raw': {'dish_reference': ref}, 'provenance': {'dish_reference': ref}}
    result = m.structured(original)
    assert result['dish_reference'] == 'recipe:RL000001:retired-123'
    assert result['recipe_ref']['id'] == 'R000001'
    assert result['candidate_key'] == 'catalog:recipe:RL000001:retired-123'
    assert result['excluded_recipe_ids'] == [result['dish_reference']]
    for key in ('name', 'plan', 'raw', 'provenance'):
        assert result[key] == original[key]
    for untouched in (f'recipe:{missing}:retired-123', f'food:{old}:123',
                      f'prefix-recipe:{old}:123', f'recipe:{old}:123/other'):
        assert m.structured({'dish_reference': untouched})['dish_reference'] == untouched


def test_valid_identity_maps_cannot_change_a_subtree_without_a_uuid_token():
    old = str(uuid4())
    m = CatalogIdentityMap(releases={old: 'RL000001'}, recipes={f'recipe:{old}:1': 'R000001'})
    for value in (None, True, 0, 'RL000001', {'release_id': 'RL000001'},
                  {'nutrition': {'energy_kcal': 12.5, 'fiber_g': None}},
                  {'재료': [{'id': '10000recipe:123', 'quantity_g': 5}]},
                  {'candidate_key': 'catalog:10000recipe:123', 'plan': {'ratio': 0.5}}):
        assert not re.search(r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}', json.dumps(value), re.I)
        assert m.structured(value) == value
    # JSON Unicode escaping does not obscure the ASCII identity that needs mapping.
    value = {'출처릴리스': old, 'dish_reference': f'recipe:{old}:retired'}
    assert old in json.dumps(value, ensure_ascii=True)
    assert m.structured(value) != value


@pytest.mark.parametrize('value', ['RL000001', str(uuid4())])
def test_outside_meal_food_reference_accepts_exact_canonical_or_legacy_release(value):
    from app.services.lg_kini_catalog_meals import FoodReference
    assert FoodReference.model_validate({'release_id': value, 'food_id': 'natural-food'}).release_id == value


@pytest.mark.parametrize('value', ['R000001', 'EV000001', 'RL1', 'RL000001x'])
def test_outside_meal_food_reference_rejects_other_namespaces(value):
    from pydantic import ValidationError
    from app.services.lg_kini_catalog_meals import FoodReference
    with pytest.raises(ValidationError):
        FoodReference.model_validate({'release_id': value, 'food_id': 'natural-food'})


def test_outside_meal_request_nonce_remains_uuid_only():
    from pydantic import ValidationError
    from app.services.lg_kini_catalog_meals import ExternalMealInput
    nonce = uuid4()
    body = {'request_id': str(nonce), 'menu_name': 'fixture', 'meal_date': '2026-12-14',
            'participant_ids': ['M000001'], 'input_method': 'text',
            'food_ref': {'release_id': 'RL000001', 'food_id': 'natural-food'}}
    model = ExternalMealInput.model_validate(body)
    assert model.request_id == nonce and model.food_ref.release_id == 'RL000001'
    with pytest.raises(ValidationError):
        ExternalMealInput.model_validate({**body, 'request_id': 'RL000001'})


@pytest.mark.parametrize('change', ["UPDATE public.data_sources SET rights_status='review_required'",
    "UPDATE public.data_releases SET status='staging'",
    "UPDATE public.active_data_releases SET release_id='RL000002'"])
def test_short_release_rechecks_live_rights_publication_and_active_pointer_on_cache_hit(catalog_db, change):
    from app.services.public_catalog import PublicRecordMissing
    from app.services.supabase_catalog import SupabasePublicCatalog
    from app.services.integrations.cache import MemoryCache
    db, _ = catalog_db
    for table, column in [('public.data_releases', 'id'), ('public.active_data_releases', 'release_id'),
                          ('public.foods', 'release_id'), ('public_catalog_ingredient_links', 'release_id')]:
        db.execute(f'UPDATE {table} SET {column}=?', ('RL000001',))
    catalog = SupabasePublicCatalog(MemoryCache())
    assert catalog.read(db, 'mfds_nutrition', 'food', 'SYNTHETIC-FOOD').item['release_id'] == 'RL000001'
    assert catalog.read(db, 'mfds_nutrition', 'food', 'SYNTHETIC-FOOD').cache_status == 'hit'
    db.execute(change)
    with pytest.raises(PublicRecordMissing):
        catalog.read(db, 'mfds_nutrition', 'food', 'SYNTHETIC-FOOD')
