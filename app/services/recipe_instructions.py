"""Follow only an explicitly reviewed local recipe -> public recipe link."""
import hashlib
import json
from pathlib import Path

from .public_catalog import service, PublicRecordMissing

LINKS = Path(__file__).resolve().parents[2] / 'app/config/recipe_instruction_links.json'


def ingredient_fingerprint(db, recipe_id):
    rows = [dict(row) for row in db.execute('SELECT ingredient_id,quantity_g FROM recipe_ingredients WHERE recipe_id=? ORDER BY ingredient_id', (recipe_id,))]
    return hashlib.sha256(json.dumps(rows, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def _instruction_links():
    links = json.loads(LINKS.read_text(encoding='utf-8'))
    if (not isinstance(links, dict) or links.get('version') != 1 or not isinstance(links.get('links'), list)
            or any(not isinstance(link, dict) for link in links['links'])):
        raise ValueError('Invalid instruction links')
    return links['links']


def linked_recipe_id(db, external_id):
    """Resolve the current, unambiguous approved mapping for a public recipe."""
    try:
        matches = [link for link in _instruction_links() if link.get('external_id') == external_id]
        if len(matches) != 1:
            return None
        recipe_id = matches[0].get('recipe_id')
        if type(recipe_id) is not int or recipe_id <= 0:
            return None
        reviewed = instructions(db, recipe_id)
        if reviewed['status'] == 'linked' and reviewed['external_id'] == external_id:
            return recipe_id
    except (PublicRecordMissing, KeyError, ValueError, OSError):
        return None
    return None


def reviewed_catalog_recipe_ids(db, public_rows):
    """Resolve only already-reviewed identities against this active catalog.

    Uses the same name, serving and ingredient fingerprint contract as
    instructions(), without reloading steps for every recommendation candidate.
    No name-only join and no link creation.
    """
    from collections import Counter
    try:
        links = _instruction_links()
    except (ValueError, OSError):
        return {}
    external_counts = Counter(str(link.get('external_id')) for link in links)
    recipe_counts = Counter(link.get('recipe_id') for link in links if type(link.get('recipe_id')) is int)
    published = {str(row['external_id']): row for row in public_rows}
    result = {}
    for link in links:
        external, local = str(link.get('external_id')), link.get('recipe_id')
        row = published.get(external)
        if (row is None or type(local) is not int or local<=0 or external_counts[external]!=1
                or recipe_counts[local]!=1 or not link.get('reviewed_at') or not link.get('review_evidence')
                or str(row['release_id'])!=link.get('release_id') or row['name']!=link.get('expected_public_name')):
            continue
        recipe = db.execute('SELECT name,servings FROM recipes WHERE id=?',(local,)).fetchone()
        if (recipe and recipe['name']==link.get('expected_recipe_name') and recipe['servings']==link.get('servings')
                and ingredient_fingerprint(db,local)==link.get('ingredients_sha256')):
            result[external] = local
    return result


def instructions(db, recipe_id):
    recipe = db.execute('SELECT id,name,servings FROM recipes WHERE id=?', (recipe_id,)).fetchone()
    if not recipe:
        raise PublicRecordMissing()
    found = [row for row in _instruction_links() if row.get('recipe_id') == recipe_id]
    unlinked = {'status': 'unlinked', 'recipe_id': recipe_id, 'steps': [],
                'message': '이 메뉴에 연결 승인된 원본 조리법이 아직 없습니다.'}
    if not found:
        return unlinked
    if len(found) != 1:
        raise ValueError('Duplicate instruction link')
    link = found[0]
    if (not link.get('reviewed_at') or not link.get('review_evidence') or
            recipe['name'] != link.get('expected_recipe_name') or
            recipe['servings'] != link.get('servings') or
            ingredient_fingerprint(db, recipe_id) != link.get('ingredients_sha256')):
        return unlinked
    result = service().read(db, 'mfds_recipe', 'recipe', link['external_id']).item
    if result['release_id'] != link.get('release_id') or result['name'] != link.get('expected_public_name'):
        return unlinked
    return {'status': 'linked', 'recipe_id': recipe_id, 'source': 'mfds_recipe',
            'external_id': result['external_id'], 'release_id': result['release_id'],
            'name': result['name'], 'steps': result['steps'],
            'message': '원본 레시피의 조리 순서입니다. 재료·분량을 변경했다면 원본과의 차이를 확인해 주세요.'}
