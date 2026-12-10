"""Positive exclusion aliases; never proof of absence or clinical tolerance.

These initial aliases cover the explicitly requested evaluation cases. Product
composition/compound sauces still require verified ingredient declarations.
Soy food reference: childcare.go.kr official foodservice guidance, March 2025,
STCODE=11590000410, page 3 (listed in the validation documentation).
"""
import unicodedata


def key(value):
    return ''.join(unicodedata.normalize('NFKC',str(value)).casefold().split())


POSITIVE_ALIASES={
    '조개류':('조개류','조개','굴','전복','홍합','바지락','가리비'),
    '대두':('대두','두부','두유','콩나물','콩기름','된장','춘장','간장','템페','낫토','콩고기'),
    '생선':('생선','대구','동태','명태','고등어','연어','조기','민어','우럭','광어','도미','가자미','참치','삼치','멸치','아귀','장어','코다리','황태','북어'),
    '어류':('어류','생선','대구','동태','명태','고등어','연어','조기','민어','우럭','광어','도미','가자미','참치','삼치','멸치','아귀','장어','코다리','황태','북어'),
    '우유':('우유','버터','치즈','크림','유청','요거트','요구르트'),
    '참깨':('참깨','참기름','통깨','깨소금'),
    '달걀':('달걀','계란','계란흰자','계란노른자'),
    '계란':('계란','달걀'),
}


def positive_match(term,labels):
    aliases=POSITIVE_ALIASES.get(key(term),(key(term),))
    return any(alias and alias in key(label) for alias in aliases for label in labels if label)
