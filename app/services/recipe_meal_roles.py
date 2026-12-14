"""Catalog categories and local meal suitability; no inferred nutrition."""

# MFDS and Manre use different category vocabularies.
CATEGORY_ROLES = {
    '밥': 'main', '일품': 'main', '밥/죽/떡': 'main', '면/만두': 'main',
    '메인반찬': 'main', '양식': 'main', '퓨전': 'main',
    '반찬': 'side', '밑반찬': 'side', '김치/젓갈/장류': 'side',
    '국&찌개': 'soup', '국/탕': 'soup', '찌개': 'soup', '스프': 'soup',
    '샐러드': 'side',
    '후식': 'dessert', '디저트': 'dessert', '과자': 'dessert',
    '빵': 'bread', '차/음료/술': 'drink', '양념/소스/잼': 'condiment',
}


def menu_role(category, name=''):
    if category in {'빵','밥/죽/떡','기타'} and any(word in name for word in (
            '케이크','케익','쿠키','머핀','타르트','마들렌','푸딩','아이스크림','빙수','양갱','약과','호떡','도넛')):
        return 'dessert'
    if category == '빵' and any(word in name for word in ('샌드위치','햄버거','토스트')):
        return 'main'
    return CATEGORY_ROLES.get(category, 'other')


def meal_priority(category, request, name=''):
    """Explicit dishes keep their intent; normal meals prefer meal categories.

    Bread can be a breakfast or snack. Dessert/drink/condiment categories do
    not replace a regular meal when no individual dish was requested.
    Unknown categories remain eligible behind known meal categories.
    """
    if request.get('desired_menu') or request.get('inventory_recipe_external_id'):
        return 0
    role = menu_role(category, name)
    if request.get('meal_type') == 'snack':
        return 0 if role in {'dessert', 'bread'} else 1
    if role == 'main' or (role == 'bread' and request.get('meal_type') == 'breakfast'):
        return 0
    if role in {'side','soup'}:
        return 1
    return 2 if role == 'other' else 3
