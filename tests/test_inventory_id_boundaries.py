"""Inventory canonical IDs never become request, cooking or journal-line IDs."""
import pytest
from app.services.private_ids import inventory_item_id, inventory_event_id, uuid_id, private_id

UUID = '10000000-0000-4000-8000-000000000001'

@pytest.mark.parametrize('validator,value', [(inventory_item_id,'I000001'), (inventory_event_id,'E000001'),
    (inventory_item_id,UUID), (inventory_event_id,UUID)])
def test_current_inventory_and_original_uuid_identities(validator,value):
    assert validator(value)==value

@pytest.mark.parametrize('validator,value', [(inventory_item_id,'E000001'),(inventory_event_id,'I000001'),
    (inventory_item_id,'I1'),(inventory_item_id,'I000001x'),(inventory_event_id,'E000001/extra'),
    (inventory_event_id,'RC000001'),(uuid_id,'I000001'),(uuid_id,'E000001'),
    (private_id,'I000001'),(private_id,'E000001')])
def test_inventory_namespaces_do_not_relax_other_identity_validation(validator,value):
    with pytest.raises(ValueError):validator(value)
