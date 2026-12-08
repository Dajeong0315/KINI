"""Bounded publisher Recipe JSON-LD receipts, no family/user text or inference."""
from hashlib import sha256
from html import unescape
from html.parser import HTMLParser
import json
import re
from urllib.parse import urlsplit,urlunsplit
import requests
from .substitution_search import approved_recipe_url,PublicEvidenceCache,SearchUnavailable

class RecipeScripts(HTMLParser):
    def __init__(self):super().__init__();self.keep=False;self.parts=[];self.scripts=[]
    def handle_starttag(self,tag,attrs):
        if tag=='script':self.keep=dict(attrs).get('type','').casefold()=='application/ld+json';self.parts=[]
    def handle_data(self,text):
        if self.keep:self.parts.append(text)
    def handle_endtag(self,tag):
        if tag=='script' and self.keep:self.scripts.append(''.join(self.parts));self.keep=False

def _recipes(value,depth=0):
    if depth>15:return
    if isinstance(value,list):
        for item in value[:100]:yield from _recipes(item,depth+1)
    elif isinstance(value,dict):
        types=value.get('@type',[]);types=[types] if isinstance(types,str) else types
        if isinstance(types,list) and 'Recipe' in types:yield value
        if '@graph' in value:yield from _recipes(value['@graph'],depth+1)

def _steps(value):
    if isinstance(value,str):return [unescape(re.sub('<[^>]+>',' ',value)).strip()]
    if isinstance(value,list):return [s for item in value[:100] for s in _steps(item)]
    if isinstance(value,dict):return _steps(value.get('text',value.get('itemListElement',[])))
    return []

def parse_document(url,html):
    parser=RecipeScripts();parser.feed(html)
    result=[]
    for script in parser.scripts[:30]:
        try:objects=list(_recipes(json.loads(script)))
        except (ValueError,TypeError,RecursionError):continue
        for raw in objects[:5]:
            ingredients=raw.get('recipeIngredient');steps=_steps(raw.get('recipeInstructions'))
            if (not isinstance(raw.get('name'),str) or not isinstance(ingredients,list) or not 1<=len(ingredients)<=100 or
                any(not isinstance(i,str) or not 1<=len(i)<=300 for i in ingredients) or not 1<=len(steps)<=100 or
                any(not 1<=len(s)<=2000 for s in steps)):continue
            # Preserve quantity/yield/time strings as published. No cup→g,
            # portion estimate, food identity mapping or model completion.
            snapshot={'name':unescape(raw['name']),'recipeIngredient':ingredients,
                'recipeInstructions':steps,'recipeYield':raw.get('recipeYield'),
                'totalTime':raw.get('totalTime'),'cookTime':raw.get('cookTime')}
            encoded=json.dumps(snapshot,ensure_ascii=False,sort_keys=True,separators=(',',':'))
            result.append({'url':url,'snapshot':snapshot,'sha256':sha256(encoded.encode()).hexdigest(),
                'source_format':'publisher_schema_org_Recipe','status':'unreviewed_document',
                'field_review_required':True,'selection_allowed':False})
    return result

def fetch_document(url, *, cache=None):
    if not approved_recipe_url(url):raise SearchUnavailable('unapproved_recipe_source')
    parsed=urlsplit(url);url=urlunsplit((parsed.scheme,parsed.netloc,parsed.path,'',''))
    cache=cache if cache is not None else PublicEvidenceCache()
    key='kini:v1:public:recipe-document:'+sha256(url.encode()).hexdigest()
    cached=cache.get(key)
    if cached:
        try:
            value=json.loads(cached)
            if value.get('url')==url and isinstance(value.get('recipes'),list):return {**value,'document_cache':'hit'}
        except (ValueError,TypeError):pass
    try:
        with requests.Session() as session:
            session.trust_env=False
            with session.get(url,timeout=(2,10),allow_redirects=False,stream=True) as response:
                response.raise_for_status()
                if response.status_code!=200:raise ValueError('publisher_redirect_or_status')
                data=bytearray()
                for chunk in response.iter_content(8192):
                    data.extend(chunk)
                    if len(data)>1048576:raise ValueError('publisher_document_too_large')
                html=data.decode('utf-8')
        value={'url':url,'html_sha256':sha256(data).hexdigest(),'recipes':parse_document(url,html)}
        cache.set(key,json.dumps(value,ensure_ascii=False).encode(),86400)
        return {**value,'document_cache':'miss'}
    except (requests.RequestException,ValueError,UnicodeError):raise SearchUnavailable('publisher_document_unavailable') from None
