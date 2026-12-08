"""Reviewed lexical aliases for public culinary text, not nutrition or allergy.

Cocktail shrimp remains distinct: generic shrimp evidence alone does not prove
its processing form, species, edible mass or allergen equivalence.
"""
import re
import unicodedata

ALIASES={
 '새우':('새우','shrimp','shrimps','prawn','prawns'),
 '칵테일새우':('칵테일새우','cocktail shrimp'),
 '가리비':('가리비','scallop','scallops'),
 '닭고기':('닭고기','chicken'),
 '쌀':('쌀','rice'),
 '밥':('밥','cooked rice'),
 '두부':('두부','tofu'),
 '오징어':('오징어','squid'),
}

def key(value):return re.sub(r'\s+','',unicodedata.normalize('NFKC',value)).casefold()

def terms(value):
 k=key(value)
 return next((v for v in ALIASES.values() if any(key(t)==k for t in v)),(value,))

def canonical_food(value):return key(terms(value)[0])

def pattern(value):
 return '(?:'+'|'.join((re.escape(t) if re.search('[가-힣]',t) else r'(?<![a-z])'+re.escape(t)+r'(?![a-z])') for t in terms(value))+')'

def present(text,value):return re.search(pattern(value),text,re.I) is not None
