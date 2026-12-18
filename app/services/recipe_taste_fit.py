"""Compare declared tastes with culinary clues in the public recipe, locally."""
from typing import Literal

from .member_tastes import LEVELS


# Per-request preferences only. They never change profiles or safety checks.
MenuPreference = Literal['mild', 'spicy', 'less_sweet', 'less_salty', 'light',
                         'hearty', 'soup', 'less_oily', 'lower_calorie', 'quick', 'different']
PREFERENCE_LABELS = {
    'mild':'순한 맛', 'spicy':'매운맛', 'less_sweet':'덜 단 맛', 'less_salty':'싱거운 맛',
    'light':'가벼운 한 끼', 'hearty':'든든한 한 끼', 'soup':'국물 요리',
    'less_oily':'덜 기름진 요리', 'lower_calorie':'낮은 열량', 'quick':'짧은 조리 시간',
    'different':'직전 추천 제외',
}
OPPOSITES = {'mild':'spicy', 'spicy':'mild', 'light':'hearty', 'hearty':'light'}


def menu_preference_score(recipe, nutrition, minutes, preferences):
    """Order eligible dishes by evidence. No seasoning or nutrition guarantees."""
    if not preferences:
        return 0
    title = ''.join(recipe['name'].split())
    signals = []
    if 'mild' in preferences or 'spicy' in preferences:
        ingredients = ' '.join(line['name'] for line in recipe['ingredients'] if isinstance(line.get('name'), str))
        mild = any(word in title.replace('단순한','') for word in TITLE_LEVELS['spiciness'][0][1])
        spicy = any(word in title for word in ('매운','매콤','얼큰','불닭','칼칼')) and not mild
        chili = any(word in ingredients for word in ('청양고추','고추장','고춧가루','고추가루','캡사이신'))
        heat = 1 if spicy else 0.5 if chili else -1 if mild else 0
        signals.append(-heat if 'mild' in preferences else heat)
    if 'soup' in preferences:
        signals.append(int(recipe.get('category') in {'국','탕','국물','국&찌개','찌개'} or
            any(w in title for w in ('찌개','전골','국물','스프','수프','국밥','탕면')) or
            title.endswith(('국','탕')) and not title.endswith(('맛탕','사탕'))))
    if 'light' in preferences or 'hearty' in preferences:
        styles = dish_styles(recipe, {}, title)
        weight = int('hearty_meal' in styles) - int('light_meal' in styles)
        signals.append(weight if 'hearty' in preferences else -weight)
        if nutrition.get('energy_kcal'):
            # Use energy only as secondary evidence when no style is listed.
            signals.append((1 if 'hearty' in preferences else -1) * float(nutrition['energy_kcal']) /
                           (500 + float(nutrition['energy_kcal'])) * 0.25)
    if 'less_oily' in preferences:
        signals.append(-int(any(w in title for w in ('튀김','튀긴','돈가스','돈까스','프라이드'))))
    # Scale unlike units before combining hints. These are not intake targets.
    for code, key, scale in [('lower_calorie','energy_kcal',500), ('less_salty','sodium_mg',500),
                            ('less_sweet','sugar_g',10), ('less_oily','fat_g',10), ('quick','minutes',20)]:
        if code not in preferences:
            continue
        value = minutes if key == 'minutes' else nutrition.get(key)
        # Bounded comparison, never interpret missing values as zero intake.
        if value is not None and value >= 0:
            signals.append(scale / (scale + float(value)))
    return sum(signals)


# Ordered from mildest to strongest. Unmarked recipes have unknown seasoning.
TITLE_LEVELS = {
    'spiciness': (('mild', ('순한', '순하게', '안매운', '맵지않', '매운맛없이')),
                  ('medium', ('매콤', '칼칼', '얼큰')), ('hot', ('매운', '불닭'))),
    'saltiness': (('light', ('저염', '무염', '싱겁게', '짜지않', '안짠')),
                 ('normal', ('보통간',)), ('salty', ('짭짤', '짭조름', '짭쪼름', '단짠'))),
    'sweetness': (('low', ('저당', '무가당', '덜단', '달지않', '안단')),
                  ('normal', ('보통단맛',)), ('sweet', ('달콤', '달달', '단짠'))),
}
STYLE_WORDS = {
    'lightly_seasoned': ('담백', '슴슴'),
    'light_meal': ('가벼운', '샐러드'),
    'hearty_meal': ('든든', '푸짐'),
    'vegetable_based': ('야채', '채소'),
    'meat_based': ('고기덮밥', '불고기', '닭갈비', '삼겹살구이'),
    'seafood_based': ('해산물', '해물'),
    'rice_based': ('볶음밥', '비빔밥', '덮밥', '주먹밥', '김밥', '쌀밥', '리소토', '리조또'),
    'bread_noodle_based': ('국수', '파스타', '우동', '라면', '쌀국수', '샌드위치', '토스트'),
}
LEVEL_INDEX = {key: {code: index for index, (code, _) in enumerate(levels)}
               for key, levels in TITLE_LEVELS.items()}
CATEGORY_STYLES = {'밥': 'rice_based', '샐러드': 'light_meal', '빵': 'bread_noodle_based'}
STAPLES = {
    'rice_based': {'쌀', '백미', '현미', '밥', '현미밥', '잡곡밥', '찬밥'},
    'bread_noodle_based': {'식빵', '바게트', '소면', '중면', '우동면', '파스타면', '쌀국수면'},
}
FOOD_STYLES = {
    '채소류': 'vegetable_based', '버섯류': 'vegetable_based',
    '육류': 'meat_based', '어패류및기타수산물': 'seafood_based', '어패류': 'seafood_based',
    '갑각류': 'seafood_based', '어류': 'seafood_based', '패류': 'seafood_based',
}


def dish_styles(recipe, catalog, title):
    styles = {style for style, words in STYLE_WORDS.items() if any(word in title for word in words)}
    if recipe.get('category') in CATEGORY_STYLES:
        styles.add(CATEGORY_STYLES[recipe['category']])
    for line in recipe.get('role_ingredients', ()):
        name, role = line.get('name'), line.get('source_role')
        if (not isinstance(name, str) or not name.strip() or role in ('garnish', 'auxiliary') or
                line.get('mapping_status') in ('연결 확인 필요', '기존 연결 확인 필요', 'pending', 'unreviewed')):
            continue
        food = ''.join(name.split())
        if role != 'main' and food not in title:
            continue
        for style, staples in STAPLES.items():
            if food in staples:
                styles.add(style)
        category = (catalog.get(line.get('ingredient_id'), {}).get('category') or '').replace(' ', '')
        if category in FOOD_STYLES:
            styles.add(FOOD_STYLES[category])
    return styles


def recipe_taste_score(recipe, catalog, participants):
    if not participants:
        return 0.
    title = ''.join(recipe['name'].split())
    styles = dish_styles(recipe, catalog, title)
    strengths = {}
    for key, levels in TITLE_LEVELS.items():
        # Remove the mild phrase first so "안 매운" is not also read as "매운".
        remaining = title.replace('단순한', '')
        matches = []
        for index, (_, words) in enumerate(levels):
            if any(word in remaining for word in words):
                matches.append(index)
                for word in words:
                    remaining = remaining.replace(word, '')
        if len(matches) == 1:
            strengths[key] = matches[0]
    total = 0.
    for person in participants:
        signals = []
        for key in LEVELS:
            wanted = person.get(key)
            if wanted is not None:
                distance = abs(LEVEL_INDEX[key][wanted] - strengths[key]) if key in strengths else None
                signals.append(0 if distance is None else (1, -0.5, -1)[distance])
        if person.get('meal_styles'):
            signals.append(int(not styles.isdisjoint(person['meal_styles'])))
        if signals:
            total += sum(signals) / len(signals)
    return round(total / len(participants), 4)
