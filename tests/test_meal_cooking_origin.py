from types import SimpleNamespace

import pytest
from flask import Flask

from app.services import lg_kini_api, lg_kini_reporting


@pytest.mark.parametrize(
    ('origin_column', 'stored_origin', 'expected', 'expects_lookup'),
    [
        (False, None, None, False),
        (True, None, ['cook-a'], True),
        (True, ['cook-original'], ['cook-original'], False),
        (True, [], [], False),
    ],
)
def test_meal_detail_reads_origin_without_reattaching_it_to_items(
    monkeypatch, origin_column, stored_origin, expected, expects_lookup,
):
    items = [{'cooking_session_id': 'cook-a'}, {'cooking_session_id': 'cook-b'}]
    row = {'items': items}
    if origin_column:
        row['cooking_origin'] = stored_origin
    calls = []

    def execute(query, args):
        calls.append(args)
        if 'cooking_sessions' in query:
            assert 'account_id=?' in query
            return SimpleNamespace(fetchall=lambda: [{'id': 'cook-a'}])
        return SimpleNamespace(fetchone=lambda: row)

    monkeypatch.setattr(lg_kini_api, 'entity_id', str)
    monkeypatch.setattr(lg_kini_reporting, 'hydrate', lambda repo, value: {'items': value['items']})
    repo = SimpleNamespace(account_id='household-a', db=SimpleNamespace(execute=execute))
    with Flask(__name__).app_context():
        result = lg_kini_api.meal_detail.__wrapped__(repo, None, 'meal-a').get_json()
    assert result['items'] == items
    assert ('original_cooking_session_ids' in result) is origin_column
    assert result.get('original_cooking_session_ids') == expected
    assert calls == [('household-a', 'meal-a')] + (
        [('household-a', ['cook-a', 'cook-b'])] if expects_lookup else []
    )
