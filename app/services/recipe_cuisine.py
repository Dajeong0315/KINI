"""Conservative name evidence shared by catalog retrieval and final safety filtering."""
from typing import Literal

Cuisine = Literal['korean', 'western', 'chinese', 'japanese', 'other']
CUISINE_LABELS = {'korean': '한식', 'western': '양식', 'chinese': '중식', 'japanese': '일식', 'other': '기타'}
CUISINE_TERMS = {
    'korean': ('한식', '한국식', '김치', '불고기', '비빔밥', '된장', '고추장', '잡채', '전골', '찌개', '국밥', '나물', '갈비', '김밥', '떡볶이', '삼계탕'),
    # Preserve the deployed western matching contract.
    'western': ('파스타', '스파게티', '그라탱', '리조또', '피자', '스테이크', '샐러드', '수프'),
    'chinese': ('중식', '중국식', '짜장', '자장', '짬뽕', '탕수', '마파', '깐풍', '깐쇼', '유린기', '양장피', '팔보채', '고추잡채', '동파육', '멘보샤', '라조기', '어향'),
    'japanese': ('일식', '일본식', '초밥', '스시', '사시미', '우동', '소바', '라멘', '돈부리', '규동', '가츠동', '오야코동', '스키야키', '오코노미야키', '타코야키', '야키소바', '오차즈케', '차완무시'),
}


def cuisine_terms(cuisine: str) -> tuple[str, ...]:
    try:
        return CUISINE_TERMS[cuisine]
    except KeyError:
        raise ValueError('지원하는 음식 유형을 확인해 주세요.') from None


def matches_cuisine(name: str, cuisine: str | None) -> bool:
    # `other` is a persisted classification, not a name-search term.
    return cuisine is None or (cuisine != 'other' and any(term in name for term in cuisine_terms(cuisine)))
