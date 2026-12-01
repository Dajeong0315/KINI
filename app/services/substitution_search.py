"""Bounded public-food evidence search; profiles never become search queries.

Search results are untrusted leads, not allergy clearance or a prescription.
Confirmed substitution needs database nutrition/allergen evidence as well.
"""
from contextlib import closing
from decimal import Decimal, InvalidOperation
import json
import os
from pathlib import Path
import re
import sqlite3
from urllib.parse import urlsplit

import requests

from .ai.privacy_gateway import _contains_forbidden


DOMAINS = ('foodsafetykorea.go.kr', 'mfds.go.kr', 'usda.gov')


class SearchUnavailable(RuntimeError): pass


def reserve_search():
    try:
        path = Path(os.environ['KINI_TAVILY_BUDGET_FILE'])
        mode = os.environ.get('KINI_TAVILY_BUDGET_MODE', 'limited')
        if mode not in ('limited', 'unlimited'):
            raise ValueError
        maximum = int(os.environ['KINI_TAVILY_MAX_CALLS']) if mode == 'limited' else None
        usd = Decimal(os.environ['KINI_TAVILY_MAX_USD']) if mode == 'limited' else None
        if not path.is_absolute():
            raise ValueError
        if mode == 'limited' and (not 1 <= maximum <= 5 or not usd.is_finite() or not 0 < usd <= Decimal('0.04')):
            raise ValueError
        if not path.exists():
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600); os.close(fd)
        with closing(sqlite3.connect(path, timeout=2)) as db, db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('CREATE TABLE IF NOT EXISTS budget (id INTEGER PRIMARY KEY CHECK(id=1),calls INTEGER NOT NULL,reserved_usd TEXT NOT NULL)')
            db.execute("INSERT OR IGNORE INTO budget VALUES (1,0,'0')")
            calls, used = db.execute('SELECT calls,reserved_usd FROM budget WHERE id=1').fetchone()
            if mode == 'limited' and (calls >= maximum or Decimal(used) + Decimal('0.008') > usd):
                raise SearchUnavailable('search_budget_exhausted')
            db.execute('UPDATE budget SET calls=?,reserved_usd=? WHERE id=1',
                       (calls + 1, str(Decimal(used) + Decimal('0.008'))))
    except SearchUnavailable:
        raise
    except (KeyError, OSError, ValueError, InvalidOperation, sqlite3.Error):
        raise SearchUnavailable('search_budget_unavailable') from None


def approved_url(value):
    try:
        parsed = urlsplit(value)
        host = parsed.hostname or ''
        return (parsed.scheme == 'https' and parsed.port in (None, 443) and not parsed.username
                and not parsed.password and any(host == d or host.endswith('.' + d) for d in DOMAINS))
    except (TypeError, ValueError):
        return False


class TavilyPublicFoodSearch:
    def search(self, public_food_name):
        # Caller must resolve this name from an approved public catalog item,
        # never from inventory original_name, a user question or a profile.
        if (not isinstance(public_food_name, str) or not 1 <= len(public_food_name) <= 100
                or not re.fullmatch(r'[가-힣A-Za-z\s,()·/\-]+', public_food_name)
                or _contains_forbidden({'query': public_food_name})):
            raise SearchUnavailable('invalid_public_food')
        key = os.getenv('TAVILY_API_KEY')
        if not key: raise SearchUnavailable('search_not_configured')
        body = {'query': public_food_name + ' 식재료 대체 영양 성분', 'search_depth': 'basic',
                'max_results': 3, 'include_domains': list(DOMAINS),
                'include_answer': False, 'include_raw_content': False, 'auto_parameters': False}
        reserve_search()
        try:
            with requests.Session() as http:
                http.trust_env = False
                with http.post('https://api.tavily.com/search', headers={'Authorization': 'Bearer ' + key},
                               json=body, timeout=(2, 10), allow_redirects=False, stream=True) as response:
                    response.raise_for_status()
                    raw = bytearray()
                    for chunk in response.iter_content(8192):
                        raw.extend(chunk)
                        if len(raw) > 131072: raise ValueError('response_too_large')
                    data = json.loads(raw)
            if not isinstance(data, dict) or not isinstance(data.get('results'), list): raise ValueError
            sources = []
            for item in data['results'][:3]:
                if not isinstance(item, dict) or not approved_url(item.get('url')): continue
                title, content = item.get('title'), item.get('content')
                if not isinstance(title, str) or not isinstance(content, str): continue
                sources.append({'url': item['url'], 'title': title[:200], 'snippet': content[:2000]})
            return {'status': 'evidence_only', 'sources': sources, 'search_depth': 'basic',
                    'allergy_clearance': False, 'nutrition_equivalence': 'not_verified',
                    'message': '공개 검색 근거입니다. 영양 유사성·알레르기·분량을 확인하기 전에는 대체 재료로 확정하지 않습니다.'}
        except (requests.RequestException, ValueError, TypeError, KeyError):
            raise SearchUnavailable('search_failed') from None
