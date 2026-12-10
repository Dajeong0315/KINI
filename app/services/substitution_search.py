"""Bounded public-food evidence search; profiles never become search queries.

Search results are untrusted leads, not allergy clearance or a prescription.
Confirmed substitution needs database nutrition/allergen evidence as well.
"""
from contextlib import closing
from decimal import Decimal, InvalidOperation
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import time
from urllib.parse import urlsplit

import requests

from .ai.privacy_gateway import _contains_forbidden


DOMAINS = ('foodsafetykorea.go.kr', 'mfds.go.kr', 'usda.gov', 'nongsaro.go.kr',
           'extension.purdue.edu', 'extension.umn.edu', 'pulmuone.co.kr')
RECIPE_DOMAINS = ('10000recipe.com','wtable.co.kr','pulmuone.co.kr','bbcgoodfood.com',
                 'allrecipes.com','eatingwell.com','loveandlemons.com','justonecookbook.com')
DOMAINS=tuple(dict.fromkeys((*DOMAINS,*RECIPE_DOMAINS)))
DISH_TERMS = {'pasta':('파스타','pasta','spaghetti'),'fried_rice':('볶음밥','fried rice'),
    'mixed_rice':('비빔밥','bibimbap'),'rice':('밥','rice'),'stew':('찌개','stew'),
    'noodles':('국수','우동','라면','noodles'),'soup':('국','탕','수프','soup'),
    'salad':('샐러드','salad'),'stir_fry':('볶음','stir fry'),'grill':('구이','grilled'),
    'kimchi':('김치','kimchi'),'dumpling':('만두','dumpling','dumplings'),
    'pancake':('전','부침개','pancake','pancakes'),'braise':('조림','braised','braise')}
# Culinary search aliases only: never a food/nutrient identity mapping.
FOOD_TERMS = {'두부면':('두부면','tofu noodles','tofu noodle'),
    '토마토':('토마토','tomato','tomatoes'),'닭가슴살':('닭가슴살','chicken breast'),
    '쌀':('쌀','rice'),'당근':('당근','carrot','carrots')}


def approved_recipe_url(value):
    try:
        parsed=urlsplit(value); host=parsed.hostname or ''
        return (parsed.scheme=='https' and parsed.port in (None,443) and not parsed.username
            and not parsed.password and any(host==d or host.endswith('.'+d) for d in RECIPE_DOMAINS))
    except (TypeError,ValueError): return False


def term_present(text,terms):
    text=text.casefold()
    return any((term in text if re.search('[가-힣]',term)
                else re.search(r'(?<![a-z])'+re.escape(term)+r'(?![a-z])',text)) for term in terms)


def recipe_support(sources,dish,target,anchor):
    """Count explicit culinary co-use, not generic substitution/list mentions."""
    refs=[]; hosts=set(); seen=set()
    for source in sources:
        url=source.get('url','')
        if not approved_recipe_url(url): continue
        parsed=urlsplit(url); host=parsed.hostname.removeprefix('www.')
        recipe_id=re.search(r'(?:/recipe/|/en/)(\d+)',parsed.path) if host.endswith('10000recipe.com') else None
        key=(host,recipe_id[1] if recipe_id else parsed.path.rstrip('/'))
        text=source.get('title','')+' '+source.get('snippet','')
        if key in seen or not term_present(text,FOOD_TERMS.get(target,(target,))): continue
        if not term_present(text,FOOD_TERMS.get(anchor,(anchor,))): continue
        if not term_present(text,DISH_TERMS.get(dish,())): continue
        # Need preparation/ingredient evidence, not just a title or comparison.
        if not re.search(r'재료|만드는|볶아|넣고|삶아|조리|ingredients|instructions|\b(?:cook|add|mix|stir|boil)\b',text,re.I): continue
        seen.add(key); hosts.add(host)
        refs.append({'recipe_name':source['title'],'url':url,'source':'tavily_recipe',
            'excerpt':source['snippet'],'matched_ingredients':[target,anchor]})
    return {'supported':len(refs)>=3,'scope':'core_pair_in_dish_family','dish_family':dish,
        'matched_ingredients':[target,anchor],'other_recipe_count':len(refs),
        'independent_domains':len(hosts),'minimum_other_recipes':3,'references':refs,
        'independent_authors_verified':False,
        'evidence_type':'external_recipe_excerpts','reason':'corroborated_recipe_use' if len(refs)>=3 else 'insufficient_recipe_corroboration'}


class SearchUnavailable(RuntimeError): pass


class PublicEvidenceCache:
    """Public search evidence only, alongside the existing protected ledger.

    Survives B's disposable request processes. Never stores family vectors,
    private food matches. Inspection handoffs contain only a short-lived hash
    and approval boolean. Public evidence hits are revalidated before admission.
    """
    backend='public-sqlite'

    def _path(self):
        # An isolated public cache is not a new or reset API budget ledger.
        path=Path(os.environ.get('KINI_PUBLIC_EVIDENCE_CACHE_FILE') or os.environ['KINI_TAVILY_BUDGET_FILE'])
        if not path.is_absolute(): raise ValueError
        return path

    def get(self,key):
        try:
            path=self._path()
            if not path.is_file(): return None
            with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True,timeout=2)) as db:
                row=db.execute('SELECT payload FROM public_evidence_cache WHERE cache_key=? AND expires_at>?',(key,time.time())).fetchone()
                return row[0] if row else None
        except (KeyError,ValueError,OSError,sqlite3.Error):
            return None

    def set(self,key,value,ttl):
        from .integrations.cache import CacheUnavailable
        try:
            path=self._path()
            if not 0<len(value)<=65536: return
            if not path.exists():
                try:
                    fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600); os.close(fd)
                except FileExistsError:
                    pass
            with closing(sqlite3.connect(path,timeout=2)) as db,db:
                db.execute('BEGIN IMMEDIATE')
                db.execute('CREATE TABLE IF NOT EXISTS public_evidence_cache(cache_key TEXT PRIMARY KEY,payload BLOB NOT NULL,expires_at REAL NOT NULL)')
                db.execute('DELETE FROM public_evidence_cache WHERE expires_at<=?',(time.time(),))
                db.execute('INSERT OR REPLACE INTO public_evidence_cache VALUES (?,?,?)',(key,value,time.time()+ttl))
                db.execute('DELETE FROM public_evidence_cache WHERE cache_key IN (SELECT cache_key FROM public_evidence_cache ORDER BY expires_at DESC LIMIT -1 OFFSET 128)')
        except (KeyError,ValueError,OSError,sqlite3.Error):
            raise CacheUnavailable() from None

    def delete(self,key):
        from .integrations.cache import CacheUnavailable
        try:
            path=self._path()
            if not path.is_file():return
            with closing(sqlite3.connect(path,timeout=2)) as db,db:
                db.execute('DELETE FROM public_evidence_cache WHERE cache_key=?',(key,))
        except (KeyError,ValueError,OSError,sqlite3.Error):raise CacheUnavailable() from None


def reserve_search(estimated_usd=Decimal('0.008')):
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
            if mode == 'limited' and (calls >= maximum or Decimal(used) + estimated_usd > usd):
                raise SearchUnavailable('search_budget_exhausted')
            db.execute('UPDATE budget SET calls=?,reserved_usd=? WHERE id=1',
                       (calls + 1, str(Decimal(used) + estimated_usd)))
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
    def __init__(self, cache=None):
        self.cache = cache

    def replacement_evidence(self, recipe_title, source_term, target_term, inspector, *, evidence_kind='overview',retained_term=None):
        """Public culinary terms only; reuse the existing budget/timeout transport."""
        from .integrations.cache import CacheUnavailable
        from .recipe_combinations import family
        from .culinary_terms import terms as culinary_terms
        if evidence_kind not in {'overview','same_dish','retained_core','direct_substitution','texture'}:
            raise SearchUnavailable('invalid_public_food')
        terms = [recipe_title, source_term, target_term]+([retained_term] if retained_term else [])
        if any(not isinstance(t, str) or not 1 <= len(t) <= 120 or
               not re.fullmatch(r'[가-힣A-Za-z0-9\s,()·/\-\[\].]+', t) for t in terms):
            raise SearchUnavailable('invalid_public_food')
        payload = {'schema_version': 'public-replacement-search-v1', 'public_food_terms': terms}
        # This server method accepts public culinary terms only. Namespace the
        # deterministic name heuristic (e.g. 오징어); the required inspector
        # below still receives the unmodified terms before any search transport.
        if _contains_forbidden({**payload,'public_food_terms':['public_food:'+t for t in terms]}):
            raise SearchUnavailable('invalid_public_food')
        cache = self.cache if self.cache is not None else PublicEvidenceCache()
        dish=family(recipe_title)
        dish_term=DISH_TERMS.get(dish,(recipe_title,))[-1]
        def english(term):return next((t for t in culinary_terms(term) if t.isascii()),term)
        a,b=english(source_term),english(target_term)
        suffix={'overview':'recipe ingredients cooking method','same_dish':'recipe ingredients',
                'retained_core':'recipe ingredients','direct_substitution':'replace substitute instead of',
                'texture':'similar texture comparable texture'}[evidence_kind]
        # Actual alternative recipes need the target food, not co-use of the
        # allergenic source. Search both only for explicit comparison evidence.
        comparison=evidence_kind in {'direct_substitution','texture'}
        query=' '.join([dish_term,*([a] if comparison else []),b,
                        *([english(retained_term)] if retained_term else []),suffix])
        key = 'kini:v1:public:replacement-evidence:' + hashlib.sha256(query.encode()).hexdigest()
        try:
            found = json.loads(cache.get(key) or 'null')
        except (ValueError, TypeError, CacheUnavailable): found = None
        if not (isinstance(found, dict) and isinstance(found.get('sources'), list) and len(found['sources']) <= 5
                and all(isinstance(s, dict) and set(s) == {'url', 'title', 'snippet'} and approved_recipe_url(s['url'])
                        and isinstance(s['title'], str) and len(s['title']) <= 200
                        and isinstance(s['snippet'], str) and len(s['snippet']) <= 6000 for s in found['sources'])):
            try: allowed = inspector.inspect(payload)
            except Exception: raise SearchUnavailable('privacy_inspection_unavailable') from None
            if allowed is not True: raise SearchUnavailable('privacy_inspection_rejected')
            found = self._search(query, recipe_evidence=True)
            try: cache.set(key, json.dumps(found, ensure_ascii=False).encode(), 86400)
            except CacheUnavailable: pass
        return found

    def verify_combination(self,dish,target,anchor,inspector,*,cache_only=False):
        from .integrations.cache import CacheUnavailable
        if dish not in DISH_TERMS or any(not isinstance(t,str) or not 1<=len(t)<=80
            or not re.fullmatch(r'[가-힣A-Za-z0-9\s,()·/\-]+',t) for t in (target,anchor)):
            raise SearchUnavailable('invalid_public_food')
        terms=[FOOD_TERMS.get(t,(t,))[0] for t in (target,anchor)]
        english=[next((v for v in FOOD_TERMS.get(t,()) if v.isascii()),t) for t in (target,anchor)]
        query=' '.join([*terms,*english,DISH_TERMS[dish][-1],'recipe ingredients'])
        payload={'schema_version':'public-recipe-combination-v1','public_food_terms':terms,'dish_family':dish}
        if _contains_forbidden(payload) or _contains_forbidden({'query':query}): raise SearchUnavailable('invalid_public_food')
        cache=self.cache if self.cache is not None else PublicEvidenceCache()
        key='kini:v1:public:core-recipe-evidence:'+hashlib.sha256(query.encode()).hexdigest()
        cached=cache.get(key)
        found=None
        if cached:
            try:
                candidate=json.loads(cached)
                if isinstance(candidate.get('sources'),list) and len(candidate['sources'])<=5:
                    if all(isinstance(s,dict) and approved_recipe_url(s.get('url'))
                        and isinstance(s.get('title'),str) and isinstance(s.get('snippet'),str)
                        and len(s['title'])<=200 and len(s['snippet'])<=6000 for s in candidate['sources']): found=candidate
            except (ValueError,TypeError): pass
        hit=found is not None
        if found is None:
            if cache_only:return None
            from copy import deepcopy
            try: decision=inspector.inspect(deepcopy(payload))
            except Exception: raise SearchUnavailable('privacy_inspection_unavailable') from None
            if decision is not True: raise SearchUnavailable('privacy_inspection_rejected')
            found=self._search(query,recipe_evidence=True)
            try: cache.set(key,json.dumps(found,ensure_ascii=False).encode(),86400)
            except CacheUnavailable: pass
        return {**recipe_support(found['sources'],dish,target,anchor),'evidence_cache':'hit' if hit else 'miss'}

    def discover(self, recipe_title, ingredient_title=None, inspector=None,*,candidate_term=None,anchor_term=None,cache_only=False):
        # These strings must be reconstructed from the public catalog context,
        # never an arbitrary request question or internal inventory label.
        terms = [recipe_title, ingredient_title] if ingredient_title else [recipe_title]
        if candidate_term is not None:
            # An AI hypothesis is a search lead only, never an approved food.
            terms=[recipe_title,candidate_term]+([anchor_term] if anchor_term else [])
        if any(not isinstance(t, str) or not 1 <= len(t) <= 120 or
               not re.fullmatch(r'[가-힣A-Za-z0-9\s,()·/\-\[\].]+', t) for t in terms):
            raise SearchUnavailable('invalid_public_food')
        query = ' '.join(terms) + (' 레시피 재료 조리 방법' if candidate_term else ' 대체 재료 조리 방법')
        # Inspect all variable query terms in a typed public-catalog envelope.
        # The suffix is a fixed code literal, not a raw user question.
        payload = {'schema_version':'public-food-search-v1', 'public_food_terms':terms}
        if _contains_forbidden(payload) or _contains_forbidden({'query':query}):
            raise SearchUnavailable('invalid_public_food')
        from .integrations.cache import CacheUnavailable
        cache = self.cache if self.cache is not None else PublicEvidenceCache()
        cache_key = 'kini:v3:public:substitution-evidence:' + hashlib.sha256(query.encode()).hexdigest()
        try:
            cached = cache.get(cache_key)
            if cached:
                result = json.loads(cached)
                rows = result.get('sources')
                if (isinstance(rows,list) and len(rows)<=3 and all(isinstance(s,dict)
                    and set(s)=={'url','title','snippet'} and approved_url(s['url'])
                    and isinstance(s['title'],str) and len(s['title'])<=200
                    and isinstance(s['snippet'],str) and len(s['snippet'])<=2000 for s in rows)):
                    return {**result,'evidence_cache':'hit'}
        except (CacheUnavailable,ValueError,TypeError,KeyError):
            pass
        if cache_only:return None
        if inspector is None:
            from .ai.runtime_inspector import OllamaPrivacyInspector
            inspector = OllamaPrivacyInspector(timeout=10)
        try:
            from copy import deepcopy
            decision = inspector.inspect(deepcopy(payload))
        except Exception:
            raise SearchUnavailable('privacy_inspection_unavailable') from None
        if decision is not True:
            raise SearchUnavailable('privacy_inspection_rejected')
        result = self._search(query)
        try:
            cache.set(cache_key,json.dumps(result,ensure_ascii=False).encode(),86400)
        except CacheUnavailable:
            pass
        return {**result,'evidence_cache':'miss'}

    def search(self, public_food_name):
        # Caller must resolve this name from an approved public catalog item,
        # never from inventory original_name, a user question or a profile.
        if (not isinstance(public_food_name, str) or not 1 <= len(public_food_name) <= 100
                or not re.fullmatch(r'[가-힣A-Za-z\s,()·/\-]+', public_food_name)
                or _contains_forbidden({'query': public_food_name})):
            raise SearchUnavailable('invalid_public_food')
        return self._search(public_food_name + ' 식재료 대체 영양 성분')

    def _search(self, query, *, recipe_evidence=False):
        key = os.getenv('TAVILY_API_KEY')
        if not key: raise SearchUnavailable('search_not_configured')
        body = {'query': query, 'search_depth': 'advanced' if recipe_evidence else 'basic',
                'max_results': 5 if recipe_evidence else 3, 'include_domains': list(RECIPE_DOMAINS if recipe_evidence else DOMAINS),
                'include_answer': False, 'include_raw_content': 'text' if recipe_evidence else False, 'auto_parameters': False}
        reserve_search(Decimal('0.016') if recipe_evidence else Decimal('0.008'))
        try:
            with requests.Session() as http:
                http.trust_env = False
                with http.post('https://api.tavily.com/search', headers={'Authorization': 'Bearer ' + key},
                               json=body, timeout=(2, 10), allow_redirects=False, stream=True) as response:
                    response.raise_for_status()
                    raw = bytearray()
                    for chunk in response.iter_content(8192):
                        raw.extend(chunk)
                        if len(raw) > (524288 if recipe_evidence else 131072): raise ValueError('response_too_large')
                    data = json.loads(raw)
            if not isinstance(data,dict) or not isinstance(data.get('results'), list): raise ValueError
            sources = []
            for item in data['results'][:5 if recipe_evidence else 3]:
                checker=approved_recipe_url if recipe_evidence else approved_url
                if not isinstance(item, dict) or not checker(item.get('url')): continue
                title, content = item.get('title'), (item.get('raw_content') or item.get('content')) if recipe_evidence else item.get('content')
                if not isinstance(title, str) or not isinstance(content, str): continue
                sources.append({'url': item['url'], 'title': title[:200], 'snippet': content[:6000 if recipe_evidence else 2000]})
            return {'status': 'evidence_only', 'sources': sources, 'search_depth': 'basic',
                    'allergy_clearance': False, 'nutrition_equivalence': 'not_verified',
                    'message': '공개 검색 근거입니다. 영양 유사성·알레르기·분량을 확인하기 전에는 대체 재료로 확정하지 않습니다.'}
        except (requests.RequestException, ValueError, TypeError, KeyError):
            raise SearchUnavailable('search_failed') from None
