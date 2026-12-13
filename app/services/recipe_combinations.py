"""Admit only combinations repeated in other published recipe records.

This measures corpus support, not popularity or allergy/nutrition clearance.
Unknown parsing/families fail closed. Culinary aliases never establish a nutrient
or product identity mapping.
"""
from dataclasses import dataclass
import hashlib
import re
import unicodedata

from .public_catalog import service

# Conservative implementation default, not a clinical or popularity threshold.
MIN_OTHER_RECIPES = 3
FAMILIES = (
    ('pasta', ('파스타', '스파게티')),
    ('fried_rice', ('볶음밥',)), ('mixed_rice', ('비빔밥',)),
    ('rice', ('밥',)), ('stew', ('찌개',)), ('noodles', ('국수', '우동', '라면', '비빔면')),
    ('soup', ('국', '탕', '수프', '스프')), ('kimchi', ('김치',)),
    ('salad', ('샐러드',)), ('stir_fry', ('볶음',)), ('grill', ('구이',)),
)
ALIASES = {
    '칵테일새우': '새우', '손질새우': '새우',
    '스파게티': '파스타면', '스파게티면': '파스타면', '파스타면': '파스타면',
    'spaghetti': '파스타면', 'tofunoodles': '두부면',
    '멥쌀,백미,생것': '쌀', '멥쌀': '쌀', '백미': '쌀',
    '닭고기,가슴,생것': '닭가슴살', '당근,뿌리,생것': '당근',
    '닭정육':'닭고기', '닭':'닭고기',
    '펜네':'파스타면','푸실리':'파스타면','탈리아텔레':'파스타면','파스타':'파스타면',
}
NON_ANCHORS = {'물', '소금', '후추', '설탕', '식용유', '올리브유', '올리브오일', '참기름', '통깨', '깨'}
SECONDARY = NON_ANCHORS | {'마늘','생강','간장','진간장','국간장','식초','맛술','고춧가루','다진마늘','닭뼈','다시마'}
QUANTITY = re.compile(r'\(?\s*(?:\d+(?:\.\d+)?|[½¼¾⅓⅔])\s*(?:kg|mg|g|ml|mL|L|큰술|작은술|컵|개|쪽|장|대|봉|줌|술|알|팩|단|꼬집|마리|모)', re.I)


def canonical(value):
    value=unicodedata.normalize('NFKC',value).strip()
    value=re.sub(r'\([^)]*\)', '', value)
    value=re.sub(r'^(?:다진|채썬|삶은|데친)\s*', '', value)
    value=re.sub(r'\s+', '', value).casefold()
    return ALIASES.get(value,value)


def family(title):
    # Finished-dish suffixes take precedence over an ingredient such as kimchi.
    if re.search(r'(?:전|부침개|팬케이크)\s*$',title):return 'pancake'
    if re.search(r'라떼\s*$',title):return 'latte'
    if re.search(r'조림\s*$',title):return 'braise'
    found=next((code for code,terms in FAMILIES if any(t in title for t in terms)),None)
    if found:return found
    if '만두' in title:return 'dumpling'
    return None


@dataclass(frozen=True)
class ParsedIngredients:
    names: frozenset[str]
    complete: bool
    order: tuple = ()
    grams: tuple = ()
    raw_terms: tuple = ()


def parse_ingredients(text):
    text=re.sub(r'\[[^]]*\]', '', text)
    parts=[]; current=[]; depth=0
    for char in text:
        if char=='(': depth+=1
        elif char==')': depth=max(0,depth-1)
        if char in ',;\n' and depth==0:
            parts.append(''.join(current)); current=[]
        else: current.append(char)
    parts.append(''.join(current))
    names=set(); order=[]; grams=[]; raw_terms=[];complete=True
    for part in parts:
        part=part.strip()
        if not part: continue
        part=re.sub(r'^[•●■\s]+','',part)
        part=re.sub(r'^(?:필수재료|육수재료|주재료|부재료|양념|소스|재료|토핑|드레싱|육수)(?:\s*[:：]\s*|\s+)','',part)
        quantities=list(QUANTITY.finditer(part))
        if len(quantities)>1:
            complete=False; continue
        if quantities:
            name=part[:quantities[0].start()].strip(' :-')
            if '(' in name: name=name.split('(',1)[0].strip()
            tail=part[quantities[0].end():].strip(' ()')
            if tail and tail not in {'정도','이하','이상'}: complete=False
        else:
            name=re.sub(r'\s*(?:약간|적당량)$','',part).strip()
        if not name or not re.fullmatch(r'[가-힣A-Za-z][가-힣A-Za-z ·\-()]{0,60}',name):
            complete=False; continue
        normalized=canonical(name)
        raw_terms.append(name)
        names.add(normalized); order.append(normalized)
        if quantities:
            weight=re.fullmatch(r'\(?\s*(\d+(?:\.\d+)?)\s*(kg|g)',quantities[0].group(),re.I)
            if weight: grams.append((normalized,float(weight[1])*(1000 if weight[2].lower()=='kg' else 1)))
    return ParsedIngredients(frozenset(names),complete and bool(names),tuple(order),tuple(grams),tuple(dict.fromkeys(raw_terms)))


def context_ingredients(context):
    if context['ingredients']:
        names=tuple(canonical(e['public_title']) for e in context['ingredients'])
        return ParsedIngredients(frozenset(names),True,names,
            tuple((canonical(e['public_title']),e.get('grams_per_serving') or 0) for e in context['ingredients']))
    return parse_ingredients(context['wire']['ingredients_text'])


def core_combination(context,*,source_term=None,target_term=None):
    parsed=context_ingredients(context)
    title=context.get('display_recipe_title',context['wire']['recipe_title'])
    dish=family(title)
    # Core pair, not an exact recipe fingerprint. Title ingredients take
    # precedence; otherwise actual g/kg amounts identify substantial foods.
    normalized_title=canonical(title)
    named={n for n in parsed.names if n not in NON_ANCHORS and
        (n in normalized_title if len(n)>1 else normalized_title.startswith(n))}
    if normalized_title.startswith('닭'): named.update({'닭고기','닭가슴살'} & parsed.names)
    names=(set(parsed.names)-(SECONDARY-named))-NON_ANCHORS
    weights=dict(parsed.grams)
    order={n:i for i,n in enumerate(parsed.order)}
    ranked=sorted(names,key=lambda n:(n not in named,-weights.get(n,0),order.get(n,999),n))
    reason=None
    if dish is None: reason='dish_family_unconfirmed'
    elif len(names)<2: reason='insufficient_major_ingredients'
    if source_term is not None:
        source=canonical(source_term)
        if source not in parsed.names: reason='replacement_source_unconfirmed'
        explicit=context.get('retained_core_term')
        retained=[n for n in ranked if n!=source]
        if explicit is not None and canonical(explicit) in names and canonical(explicit)!=source:
            retained=[canonical(explicit)]
        if not retained: reason='insufficient_retained_ingredients'
        names={canonical(target_term),*retained[:1]}
        if len(names)<2: reason='insufficient_distinct_core_ingredients'
    else:
        names=set(ranked[:2])
    return {'dish_family':dish,'matched_ingredients':sorted(names),
        'scope':'core_pair_in_dish_family','ingredient_parsing_complete':parsed.complete,
        'search_eligible':reason is None,'reason':reason}


class CombinationIndex:
    def __init__(self,db,catalog=None,*,records=None):
        catalog=catalog or service()
        self.release_id,self.rows=records if records is not None else catalog.combination_recipe_rows(db)
        self.parsed=[(row,parse_ingredients(row['ingredients_text'])) for row in self.rows]
        self.by_family={}; self.by_ingredient={}
        for index,(row,parsed) in enumerate(self.parsed):
            self.by_family.setdefault(family(row['name']),set()).add(index)
            for name in parsed.names:
                self.by_ingredient.setdefault(name,set()).add(index)

    def check(self,context,*,source_term=None,target_term=None):
        core=core_combination(context,source_term=source_term,target_term=target_term)
        dish=core['dish_family'];names=set(core['matched_ingredients']);reason=core['reason']
        current_id=context.get('provenance',{}).get('recipe_external_id')
        current_release=context.get('provenance',{}).get('release_id')
        if current_release is not None and str(current_release)!=str(self.release_id):
            reason='recipe_release_changed'
        matches=[]; seen=set()
        if reason is None:
            matching=self.by_family.get(dish,set()).copy()
            for name in names: matching.intersection_update(self.by_ingredient.get(name,set()))
            for index in sorted(matching):
                row,other=self.parsed[index]
                if str(row['external_id'])==str(current_id) or family(row['name'])!=dish or not names<=other.names:
                    continue
                signature=hashlib.sha256((row['name'].strip()+'\n'+row['ingredients_text'].strip()).encode()).hexdigest()
                if signature in seen: continue
                seen.add(signature)
                matches.append({'recipe_external_id':row['external_id'],'recipe_name':row['name'],
                    'release_id':self.release_id})
        return {'supported':reason is None and len(matches)>=MIN_OTHER_RECIPES,
            'minimum_other_recipes':MIN_OTHER_RECIPES,'other_recipe_count':len(matches),
            'dish_family':dish,'matched_ingredients':sorted(names),'references':matches[:5],
            'scope':'core_pair_in_dish_family','ingredient_parsing_complete':core['ingredient_parsing_complete'],
            'search_eligible':reason is None,
            'reason':reason or ('repeated_recipe_support' if len(matches)>=MIN_OTHER_RECIPES else 'too_few_other_recipes')}
