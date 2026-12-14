"""Preserve historical catalog snapshots without authorizing new cooking work."""
import os
import re
from .lg_kini_repository import obj, uid

CATALOG_PREFIXES = ('10000recipe:', 'recipe:', 'kini:')


def archived_cooking(repo, identifier):
    """Account scope is mandatory; external reviewed recipes keep their own gate."""
    if os.getenv('KINI_PRIVATE_STORAGE_VERSION') != 'compact_v2':
        return None
    from .lg_kini_cooking import canonical_cooking_reference, _owned_recipe
    identifier=canonical_cooking_reference(repo,identifier)
    row = repo.db.execute(
        'SELECT * FROM kini_private.cooking_sessions WHERE account_id=? AND id=?',
        (repo.account_id, uid(identifier))).fetchone()
    if not row:
        raise PermissionError()
    reference = obj(row['recipe_ref'])
    identifier = reference.get('id', '')
    if not isinstance(identifier, str) or not (identifier.startswith(CATALOG_PREFIXES)
                                              or re.fullmatch(r'R[0-9]{6}', identifier)):
        return None
    if repo.recipes(ids=[identifier]):
        return None
    if _owned_recipe(repo, dict(row)):
        return None
    return dict(row)


def permits_replay(row, action, data):
    """Only route an existing key to its original exact-payload replay verifier."""
    if not isinstance(data, dict):
        return False
    if action == 'cooking_complete':
        return row['status'] == 'completed'
    from .cooking_storage import decode_row
    from .lg_kini_cooking_review import stored_review
    review = stored_review(decode_row(row)) or {}
    if action == 'cooking_review_save':
        return bool(review.get('request_key') and str(data.get('request_id')) == str(review['request_key']))
    if action == 'cooking_review_eat':
        return (row['status'] == 'completed' and bool(review.get('meal_request_key'))
                and str(data.get('request_id')) == str(review['meal_request_key']))
    return False
