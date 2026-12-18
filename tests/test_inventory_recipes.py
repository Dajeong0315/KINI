from contextlib import closing
from datetime import date

from app.services import inventory_recipes
from app.services.catalog_repository import publish, stage, validate
from app.services.local_identity import create_account
from app.services.recommendation_repository import open_db


def test_inventory_recipe_matches_account_scope_weights_and_expiry(monkeypatch, tmp_path):
    monkeypatch.setenv('KINI_DB_BACKEND', 'sqlite')
    monkeypatch.setenv('KINI_DB_PATH', str(tmp_path / 'stock.sqlite3'))
    monkeypatch.setenv('KINI_CATALOG_BACKEND', 'app')
    monkeypatch.setattr(inventory_recipes, 'kst_today', lambda: date(2026, 11, 30))
    password = 'synthetic-recipe-password'
    image = 'https://www.foodsafetykorea.go.kr/example/potato.jpg'
    with closing(open_db(seed_demo=False)) as db:
        with db:
            db.executemany('INSERT INTO households VALUES (?,?)', [(1, '첫 번째'), (2, '두 번째')])
            db.executemany(
                "INSERT INTO ingredients(id,name,canonical_name,source_type,requires_label_check) VALUES (?,?,?,'demo',?)",
                [(1, '감자', '감자', False), (2, '우유', '우유', False), (3, '치즈', '치즈', True)],
            )
            db.execute("""INSERT INTO ingredient_aliases(ingredient_id,alias,normalized_alias,source_type,confidence)
                VALUES (1,'포테이토','포테이토','demo',1)""")
            db.executemany("""INSERT INTO inventory_items(household_id,ingredient_id,quantity_g,expiry_date,freshness_state)
                VALUES (?,?,?,?,'good')""", [
                (1, 1, 50, '2026-11-30'), (1, 1, 60, '2026-12-01'),
                (1, 2, 50, '2026-12-01'), (1, 2, 200, '2026-11-29'),
                (1, 3, 100, '2026-12-01'), (2, 2, 300, '2026-12-01'),
            ])
            db.execute("UPDATE catalog_data_sources SET rights_status='approved' WHERE code='mfds_recipe'")
        create_account(db, 'owner-one', password, 1)
        create_account(db, 'owner-two', password, 2)
        examples = {
            'complete': '감자(50g), 포테이토 0.05kg',
            '감자 쿠키': '감자 10g, 우유 20g',
            'A 만주': '감자 10g, 치즈 20g',
            'short': '감자 10g, 우유 60g',
            'volume': '감자 10g, 우유 10ml',
            'different': '감자가루 1g',
            'label': '감자 10g, 치즈 20g',
        }
        urls = {'complete': image, 'short': image, 'volume': 'https://example.invalid/recipe.jpg'}
        release = stage(db, 'mfds_recipe', [
            {'external_id': key, 'kind': 'recipe', 'name': key, 'ingredients_text': text,
             'steps': ['조리한다.'], 'image_url': urls.get(key)}
            for key, text in examples.items()
        ], source_revision='fixture')
        assert validate(db, release) == []
        publish(db, release)

    from app.main import app
    client = app.test_client()
    path = '/api/data/inventory/recipes'

    def login(name, household):
        session = client.post('/api/auth/login', json={
            'login_name': name, 'password': password, 'household_id': household,
        })
        assert session.status_code == 200
        return {'Authorization': 'Bearer ' + session.json['access_token']}

    assert client.get(path).status_code == 401
    one = login('owner-one', 1)
    assert client.get(path + '?household_id=2', headers=one).status_code == 400
    response = client.get(path, headers=one)
    assert response.status_code == 200 and response.headers['Cache-Control'] == 'no-store'
    assert response.json['catalog_available'] is True
    assert [(recipe['external_id'], recipe['matched']) for recipe in response.json['ready']] == [
        ('complete', [{'name': '감자', 'needed_g': 100.0}]),
        ('감자 쿠키', [{'name': '감자', 'needed_g': 10.0}, {'name': '우유', 'needed_g': 20.0}]),
    ]
    assert response.json['ready'][0]['image_url'] == image
    review = {recipe['external_id']: recipe for recipe in response.json['needs_review']}
    assert set(review) == {'short', 'volume', 'label'}
    assert review['short']['missing'] == [{'name': '우유', 'missing_g': 10.0, 'available_g': 50.0}]
    assert review['short']['image_url'] == image
    assert review['volume']['image_url'] is None
    assert review['volume']['unverified'] == ['우유 10ml']
    assert review['label']['missing'] == [{'name': '치즈', 'missing_g': 20.0, 'available_g': 0.0}]

    two = login('owner-two', 2)
    second = client.get(path, headers=two).json
    assert second['ready'] == []
    assert [recipe['external_id'] for recipe in second['needs_review']] == ['short', '감자 쿠키']
    assert second['needs_review'][0]['missing'] == [{'name': '감자', 'missing_g': 10.0, 'available_g': 0.0}]


def test_preview_uses_categories_without_adding_them_to_inventory_response(monkeypatch):
    from flask import Flask, g
    from app.services import lg_kini_preview_catalog as preview

    class DB:
        def execute(self, sql, args):
            assert 'r.category' in sql
            dishes = [('녹차카라멜', '과자'), ('생크림 코코넛 파운드', '빵'), ('토스트', '빵'),
                      ('달걀 간식', '후식'), ('호두팥만주', '빵'), ('달걀말이', '반찬')]
            return [dict(id=str(n), name=name, category=category, image_url=None, cooking={},
                         estimated_cook_time_minutes=10, servings=1, ingredient_id='egg',
                         ingredient_label='달걀', storage_type='refrigerated',
                         mapping_status='이름 일치', quantity_g=30 if n < 3 else 130)
                    for n, (name, category) in enumerate(dishes)]

    monkeypatch.setattr(preview, 'recipe_stock', lambda: ({'egg': 100}, set()))
    with Flask('inventory-preview').test_request_context():
        g.db = DB()
        result = preview.inventory_recipes.__wrapped__().json
    assert [item['name'] for item in result['ready']] == ['토스트', '녹차카라멜', '생크림 코코넛 파운드']
    assert [item['name'] for item in result['needs_review']] == ['달걀말이', '달걀 간식', '호두팥만주']
    assert all('category' not in item for item in result['ready'] + result['needs_review'])
