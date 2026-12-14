"""Strict catalog identities and one-to-one administrative reference rewriting.

This module performs no database/network access or recipe matching. Raw source
payloads and frozen approval evidence retain their original bytes/identities.
"""
from copy import deepcopy
from types import MappingProxyType
import re
from uuid import UUID


_UUID_TOKEN = re.compile(r'(?i)(?<![0-9a-f])[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}(?![0-9a-f])')
_RECIPE_RELEASE = re.compile(r'recipe:([0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}):([A-Za-z0-9_.-]{1,160})')
_OPAQUE = re.compile(r'[A-Za-z0-9_:.-]{1,160}')
_PREFIX = {'release': 'RL', 'evidence': 'EV', 'recipe': 'R'}
_RELEASE_KEYS = frozenset(('release_id', 'catalog_release_id', '출처릴리스'))
_RECIPE_KEYS = frozenset(('recipe_id', 'catalog_recipe_id', 'target_recipe_id',
                          'inventory_recipe_key', 'inventory_recipe_external_id', 'dish_reference',
                          'excluded_recipe_ids', 'excluded_catalog_recipe_ids'))
_RECIPE_OBJECTS = frozenset(('recipe_ref', 'variant_ref', 'recipe', 'source'))
_IMMUTABLE = frozenset(('payload_json', 'source_payload', 'source_metadata', 'raw',
                        'raw_payload', 'original_payload', 'original_ingredient',
                        'provenance', 'plan'))


def catalog_id(value, kind):
    """Accept only the intended namespace plus its existing canonical UUID form."""
    if kind not in _PREFIX or not isinstance(value, (str, UUID)):
        raise ValueError('catalog_identity_invalid')
    text = str(value)
    if re.fullmatch(_PREFIX[kind] + r'[0-9]{6}', text):
        return text
    if kind == 'recipe':
        if not _OPAQUE.fullmatch(text) or re.fullmatch(r'(?:RL|EV)[0-9]{6}', text):
            raise ValueError('catalog_recipe_identity_invalid')
        return text
    return str(UUID(text))


def release_id(value):
    return catalog_id(value, 'release')


class CatalogIdentityMap:
    """Reviewed immutable mapping; no aliases, generated matches or fallbacks."""
    def __init__(self, *, releases=None, evidence=None, recipes=None):
        for kind, supplied in (('release', releases), ('evidence', evidence), ('recipe', recipes)):
            mapping = dict(supplied or {})
            if len(set(mapping.values())) != len(mapping):
                raise ValueError('catalog_identity_mapping_not_injective')
            for old, new in mapping.items():
                catalog_id(old, kind)
                if not re.fullmatch(_PREFIX[kind] + r'[0-9]{6}', str(new)):
                    raise ValueError('catalog_identity_target_namespace_invalid')
                # Natural source keys and existing short canonical IDs are stable.
                if not _UUID_TOKEN.search(str(old)) or old == new:
                    raise ValueError('catalog_identity_mapping_requires_legacy_uuid')
            setattr(self, kind, MappingProxyType(mapping))

    def canonical(self, value, kind):
        mapping = getattr(self, kind)
        if value in mapping:
            return mapping[value]
        # An archived donor reference need not be a current recipe PK. Preserve
        # its external key and unavailable status; only reissue its owned release.
        if kind == 'recipe' and (parts := _RECIPE_RELEASE.fullmatch(value)):
            release = self.release.get(parts[1])
            if release is not None:
                return f'recipe:{release}:{parts[2]}'
        return value

    def structured(self, payload):
        """Rewrite only owned, exact typed references; never string replacement.

        Callers choose the structured column. Entire raw/immutable subtrees are
        copied unchanged, including approved plan evidence and source SHA input.
        Unknown legacy references remain unavailable, never matched to a recipe.
        """
        def walk(value, key='', parent=''):
            if key in _IMMUTABLE:
                return deepcopy(value)
            if isinstance(value, dict):
                return {name: walk(child, name, key) for name, child in value.items()}
            if isinstance(value, list):
                return [walk(child, key, parent) for child in value]
            if not isinstance(value, str):
                return value
            if key in _RELEASE_KEYS:
                return self.release.get(value, value)
            if key in _RECIPE_KEYS or key == 'id' and parent in _RECIPE_OBJECTS:
                return self.canonical(value, 'recipe')
            if key == 'candidate_key' and value.startswith('catalog:'):
                old = value[len('catalog:'):]
                return 'catalog:' + self.canonical(old, 'recipe')
            return value
        return walk(payload)
