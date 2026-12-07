"""Display-only portion predictions; assumptions, not measured cooked weights.

Input is a read-only snapshot of recipes and ingredient lines.
Unit weights and portion sizes below are judgement assumptions, not official
ingredient conversions. Only the reviewed output should be applied to the DB.
"""
import hashlib
import json
import math
import re

BATCH = 'recipe-portions-20261207-v3'
MODEL_VERSION = 'portion-weight-v1'


def kind(row):
    name, cat = row['name'], row['category']
    if re.search(r'김치|깍두기|장아찌|짱아찌|짱아치|장아치|피클|소박이|동치미', name) and not re.search(r'김치.*(밥|국|찌개|전|면|말이|볶음|샐러드|잡채|조림)|김치.*찜', name):
        return 'preserve'
    if re.search(r'주스|쥬스|스무디|에이드|라떼|밀크티|화채|식혜|수정과|차$', name) and not re.search(r'빙수|전|조림', name):
        return 'drink'
    if re.fullmatch(r'(양념장|드레싱|[가-힣]+소스)', name):
        return 'sauce'
    if cat == '후식' or re.search(r'쿠키|케이크|케익|머핀|타르트|마들렌|빙수|푸딩|젤리|샤베트|아이스크림|양갱|찰빵|호떡|약과|크루아상|크루아쌍|바게트|바케트|브레드|베이글|소보로|크루핀|빵$|다쿠아즈|타르틴', name):
        return 'dessert'
    if cat == '밥' or re.search(r'밥|리소토|리조또|라이스|죽$|국수|파스타|스파게티|우동|칼국수|냉면|비빔면|샌드위치|햄버거|피자|라자냐|짜장면|짬뽕', name):
        return 'staple'
    if cat == '국&찌개' or re.search(r'국$|찌개|전골|스프|수프|탕$', name):
        return 'soup'
    if cat == '일품' or re.search(r'스테이크|돈가스|돈까스|커틀렛|삼계탕|갈비찜|닭볶음탕|백숙|그라탕', name):
        return 'main'
    return 'side'


def group(name):
    if re.search(r'소금|간장|고추장|된장|쌈장|식초|설탕|올리고당|물엿|꿀|후추|후춧|마늘|생강|참깨|통깨|깨소금|검은깨|흑임자|참기름|들기름|식용유|올리브.*오일|올리브유|콩기름|포도씨유|대두유|카놀라유|현미유|튀김기름|튀김용|고춧가\s*루|고추가루|전분|녹말|카레가루|소스|드레싱|파우더|베이킹|계피|바닐라|허브|파슬리|월계수|정종|청주|맛술|와인|미림|다시마|국멸치|고추기름|들깨가루|레몬즙|라임즙|사과즙|유자청|매실청|조청|액젓|젓국|새우젓|머스터드|케첩|케찹|마요네즈|겨자|다진\s*파|커피|바질|오레가노|타임|두반장|인스턴트.*이스트', name):
        return 'seasoning'
    if re.search(r'^물$|육수|국물|다시물|쌀뜨물|생수|보리차|탄산수', name):
        return 'water'
    if re.search(r'우유|두유|요거트|요구르트|생크림|주스|쥬스|식혜|탄산수|코코넛밀크', name):
        return 'liquid'
    if re.search(r'쌀|찹쌀|현미|보리|잡곡|퀴노아|귀리', name) and not re.search(r'밥|가루|누룽지|튀밥|쌀국수', name):
        return 'drygrain'
    if re.search(r'밥|누룽지|떡|식빵|바게트|또띠아|토르티야|빵|호떡반죽|만두피|춘권피', name):
        return 'starch'
    if re.search(r'소면|스파게티|파스타|마카로니|푸실리|쌀국수|당면|건면|메밀면', name):
        return 'drynoodle'
    if re.search(r'칼국수|우동|중화면|생면|라면|쫄면|냉면|국수|면$', name):
        return 'wetnoodle'
    if re.search(r'가루|강력분|박력분|중력분|밀가루', name):
        return 'flour'
    if re.search(r'두부|콩|팥|렌틸|병아리콩|메밀묵|도토리묵|청포묵', name):
        return 'bean'
    if re.search(r'쇠고기|소고기|소갈비|우둔|등심|안심|돼지|돈육|삼겹|목살|닭|오리|소시지|햄|베이컨|달걀|계란|난황|난백|메추리알|양지|홍두깨|갈비|차돌|사태|전복|새우|오징어|문어|낙지|쭈꾸미|주꾸미|조개|바지락|모시|홍합|꼬막|게살|대게|꽃게|참치|연어|대구|명태|동태|황태|북어|고등어|삼치|가자미|도미|갈치|장어|멸치|생선|흰살|해물|어묵|맛살|굴$|굴\(|달팽이|미더덕|아귀|임연수|병어|꽁치', name):
        return 'protein'
    if re.search(r'치즈|버터|초콜릿|초콜렛|초코|크림치즈|잣|호두|땅콩|아몬드', name):
        return 'rich'
    return 'vegetable'


def grams(line):
    name, qty, unit, weight, original = line
    if weight is not None and 0 < float(weight) < 100000:
        return float(weight), False
    if qty is None or float(qty) <= 0:
        # A unitless amount is only used as an explicitly marked gram assumption.
        match = re.fullmatch(r'[^0-9]+\s+(\d+(?:\.\d+)?)',original.strip())
        return (float(match[1]),True) if match else (0,True)
    qty = float(qty)
    if unit in ('g', '그램', 'ml', 'mL', '㎖', 'cc'):
        return qty, unit not in ('g', '그램')
    if unit in ('kg', '킬로그램', 'L', 'l', '리터'):
        return qty * 1000, unit not in ('kg', '킬로그램')
    if unit in ('큰술', 'T', 'Ts'):
        return qty * 15, True
    if unit in ('작은술', 't', 'ts'):
        return qty * 5, True
    if unit == '컵':
        return qty * (160 if re.search(r'쌀|현미|찹쌀|잡곡|보리', name) else 150 if name == '밥' else 110 if group(name) == 'flour' else 200), True
    if unit in ('공기', '공깃밥'):
        return qty * 200, True
    if unit in ('단', '묶음'):
        return qty * (20 if '깻잎' in name else 1000 if re.search(r'열무|얼갈이|갓|총각무', name) else 250), True
    if unit in ('포기', '통'):
        return qty * (800 if '양배추' in name else 2000 if '배추' in name else 300), True
    if unit in ('봉', '봉지', '팩', '모'):
        return qty * (300 if re.search(r'두부|콩나물|숙주|떡', name) else 200), True
    if unit == '토막':
        return qty * 85, True
    if unit in ('마리', '쪽', '톨', '장', '개', '알', '대', '줄기', '뿌리', '잎', '조각', '덩이', '덩어리', '캔', '근'):
        if unit == '근': return qty * 600, True
        choices = [(r'노른자|난황', 18), (r'흰자|난백', 32), (r'메추리알', 10), (r'달걀|계란', 50), (r'두부', 300), (r'닭.*날개|닭봉', 40), (r'닭.*다리', 150), (r'닭.*가슴', 150), (r'닭|오리', 600),
                   (r'마늘', 5), (r'생강', 10), (r'양파', 200), (r'감자|고구마', 150),
                   (r'오이|당근|애호박|주키니', 200), (r'단호박|땅콩호박', 700),
                   (r'가지', 150), (r'대추', 5), (r'건포도|은행', 2), (r'호두', 4), (r'밤', 15), (r'단감|감$', 180), (r'사과|배$', 250), (r'바나나', 100), (r'키위|레몬', 80),
                   (r'토마토', 15 if '방울' in name else 180), (r'파프리카|피망', 150),
                   (r'고추', 10), (r'대파', 30), (r'쪽파|실파|부추', 5), (r'새송이', 60),
                   (r'표고|양송|느타리', 15), (r'팽이', 100), (r'치즈', 20), (r'식빵', 30),
                   (r'또띠아', 40), (r'만두피|춘권피', 10), (r'새우', 15), (r'오징어', 250),
                   (r'문어', 500), (r'낙지|주꾸미', 100), (r'전복', 40), (r'바지락|조개|홍합', 10),
                   (r'멸치|잣', 1), (r'굴', 10), (r'가자미|갈치|대구|고등어|삼치|돔|조기|생선', 250), (r'배추', 50),
                   (r'무$', 1000), (r'상추|깻잎', 2), (r'김$', 2), (r'떡', 20), (r'달팽이', 10)]
        for pattern, value in choices:
            if re.search(pattern, name): return qty * value, True
        return qty * (5 if unit in ('잎','톨') else 20 if unit in ('장','조각','쪽','대','줄기','뿌리') else 100), True
    return 0, True


def estimate(row):
    dish = kind(row)
    totals = dict.fromkeys(('seasoning','water','liquid','drygrain','starch','drynoodle','wetnoodle','flour','bean','protein','rich','vegetable'), 0.)
    assumptions, missing = [], []
    anchors = []
    for line in row['lines']:
        weight, assumed = grams(line)
        category = group(line[0])
        if re.search(r'꼬막|바지락|모시조개|홍합|조개',line[0]) and not re.search(r'살|깐|손질',line[0]):
            weight *= 0.25
            assumed = True
        totals[category] += weight
        if assumed and category not in ('seasoning', 'water'):
            (assumptions if weight else missing).append(line[4])
        if weight and category not in ('seasoning','water'):
            anchors.append({'ingredient':line[0],'grams_estimate':round(weight,1),'assumed_unit_weight':assumed,'group':category})
    t = totals
    if dish == 'side' and t['drygrain'] + t['drynoodle'] + t['wetnoodle'] >= 75:
        dish = 'staple'
    starch = t['drygrain']/75 + t['drynoodle']/90 + t['wetnoodle']/180 + t['starch']/180
    solids = sum(t[k] for k in ('starch','wetnoodle','flour','bean','protein','rich','vegetable')) + t['drygrain']*2.5 + t['drynoodle']*2
    if dish == 'preserve':
        ratio = (t['vegetable']+t['protein']+t['bean'])/50
        basis = '김치·절임의 채소·주재료 약 50g/인분'
    elif dish == 'drink':
        ratio = (t['liquid']+t['water']+t['vegetable']+t['bean'])/200
        basis = '음료·화채 약 200g 또는 ml/인분'
    elif dish == 'sauce':
        ratio = sum(t.values())/30
        basis = '소스 약 30g/인분'
    elif dish == 'dessert':
        ratio = (solids+t['liquid'])/(80 if re.search(r'쿠키|마들렌|강정|약과',row['name']) else 120)
        basis = '후식 주재료 약 120g/인분, 쿠키·마들렌·강정 80g/인분'
    elif dish == 'staple':
        ratio = max(starch, t['flour']/80, t['protein']/150, (solids+t['liquid'])/400)
        if re.search(r'죽$',row['name']):
            ratio=max(ratio,(solids+t['liquid']+t['water'])/350)
        basis = '밥 180g·생쌀 75g·건면 90g·생면 180g/인분, 주재료 총량 함께 비교'
    elif dish == 'soup':
        ratio = max(t['protein']/100, (solids+t['liquid'])/250, t['water']/400)
        basis = '국·찌개 단백질 주재료 100g·건더기 250g·육수 400ml/인분'
    elif dish == 'main':
        ratio = max(t['protein']/150, (solids+t['liquid'])/300, starch)
        basis = '일품 단백질 주재료 약 150g·전체 주재료 300g/인분'
    else:
        target = 80 if (re.search(r'나물$|무침$',row['name']) and t['protein'] < 50) else 150
        ratio = max(t['protein']/100, (solids+t['liquid'])/target)
        basis = f'반찬 단백질 주재료 약 100g·전체 주재료 {target}g/인분'
    servings = max(1, int(math.floor(ratio+0.5)))
    reason = basis
    confidence = 'low' if missing or len(assumptions)>2 or not anchors else 'medium'
    status = 'estimated'
    if not anchors:
        servings, status, confidence = None, 'insufficient_evidence', 'low'
        reason = '재료의 정량 근거가 없어 전체 인분을 추정하지 않음'
    # Individual review: do not silently treat obvious source defects as facts.
    overrides = {
        'b73ef4557a376fca906faff791a84b988a5713aac89391114b8fd2d8ca7d73c7': (2,'메밀묵 140kg는 주변 채소 12~44g과 맞지 않음. 묵 140g 오기 가정 및 채소량으로 약 2인분 추정; 원문·재료량 수정 안 함'),
        '28ce5660f9664661fc2fcc8fdfe1a6026a1d481d4b00f389980b90c69cc8bcd4': (None,'서로 다른 김치 3종이 한 레시피에 합쳐져 단일 전체 인분 산정 불가'),
        '693': (None,'제목은 수박비빔국수이나 재료는 다슬기·호박잎 된장국으로 불일치'),
        '6eef3236da03b8fdaa3dc33006387ebcb7fdf6859d84b9f4e23e2644a5b964c0': (2,'닭봉 5개는 간식 또는 반찬 약 2인분으로 판단'),
        '056440eb84dc5c79a59d5d12bfb51aa52394761f992360ef578a40b5415e760f': (50,'열무·얼갈이배추 각 1단과 오이·양파 등의 대량 물김치; 건더기 약 2.5kg를 반찬 50g씩 제공하는 기준'),
        '7bcfb72a584930aca8372be3ea76f2a8b6b2e2a8314492014d45735e73ae29ac': (20,'작은 양파 10개를 반 개씩 곁들이는 김치 반찬으로 판단'),
        '574': (3,'찹쌀가루 200g과 고명을 이용한 원소병 후식 약 3인분; 잣 10알을 1,000g으로 환산하지 않음'),
        '163': (4,'껍데기 포함 꼬막 1kg의 가식량을 약 250g으로 가정하고 달래·파프리카를 더한 반찬 약 4인분'),
        '1070': (4,'두부 400g·소고기 60g·채소를 중심으로 반찬 약 4인분. 튀김옷과 맥주를 전량 섭취량으로 계산하지 않음'),
        '22fd2b7cf0ba152a7fb559bf9577b3f536a5a1bc494fbf138e38650af0d2c5e8': (4,'귤 2개 껍질·물 4컵 원문을 검토해 약 200ml씩 4잔으로 판단'),
        '5fa2afaaa9dc2dcbed7bfc89aa33e977e624c8abcac8d63535a031cab984f40b': (3,'작은 김치 1/3포기·오징어 한 줌·밀가루 1국자 반·부침가루 1국자를 이용한 전 반찬 약 3인분'),
        'ae897a040dc7280c4301eba229580459664ef91c7fb3af1976e9683c168d9246': (3,'조리법의 6등분 및 간식으로 2개 제공 문맥으로 호빵 2개씩 약 3인분 판단'),
        'b03d98f1634eb106d5bc4743f8cb70242260d7cd8a0ee71bb4edfd3ff20a30dc': (2,'찹쌀가루 한 그릇·우유 종이컵 반 및 두 아이가 하나씩 먹었다는 문맥으로 간식 2인분 추정'),
        '7ad72fa86f8731a7abdd83ab93e5e442c710c6e33d3a16b674a13bad0b6daed7': (4,'원문 3~4인분 범위에서 제공 인분을 4로 선택; 범위의 단일화이므로 추정으로 저장'),
        '9a368412f0afcf1adc01d1a25aa653d9143de74a567a67ff0b9213da18a1c58b': (1,'전체 재료 밥 한 공기·달걀 2개로 약 1인분 판단. 원문의 2인분은 소스 기준이므로 전체 인분에 적용 안 함'),
    }
    key=row['id'].split(':')[-1]
    if key in overrides:
        servings,reason=overrides[key]
        confidence='low'
        status='estimated' if servings is not None else 'insufficient_evidence'
    return {'id':row['id'],'name':row['name'],'servings':servings,'dish_type':dish,'status':status,
            'confidence':confidence,'method':'ingredient_portion_judgement_v3','reason':reason,
            'anchors':anchors,'unit_assumptions':assumptions,'unquantified_ingredients':missing,
            'ingredient_sha256':hashlib.sha256(json.dumps(row['lines'],ensure_ascii=False,separators=(',',':')).encode()).hexdigest(),
            'previous_servings':None,'batch_id':BATCH,'reviewed_on':'2026-12-07'}


def positive(value):
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) and number > 0 else None


def weight_prediction(row, servings):
    """Predict edible cooked weight without changing ingredients or nutrition.

    Coefficients are explicit product assumptions, not USDA per-recipe factors.
    The menu-type fallback is a reference portion, NOT an empirical average.
    """
    servings = positive(servings)
    if not servings:
        return {'status':'unavailable','per_serving_g':None,'model_version':MODEL_VERSION}
    dish = kind(row)
    default = {'preserve':50,'drink':200,'sauce':30,'dessert':120,
               'staple':300,'soup':300,'main':250,'side':80}[dish]
    totals = dict.fromkeys(('solid','protein','grain','noodle','water','oil'),0.)
    missing, converted, issues = [], [], []
    for line in row.get('lines',[]):
        name = str(line[0] or '')
        value, assumed = grams(line)
        category = group(name)
        if not math.isfinite(value) or value < 0:
            issues.append('invalid_ingredient_weight')
            continue
        if value / servings > 1500 and category not in ('water','seasoning'):
            issues.append('ingredient_weight_conflict')
        if not value:
            if category not in ('water','seasoning') and not re.search(r'양념|고명|장식|곁들임|스프|빵가루',name):
                missing.append(name)
            continue
        if assumed:
            converted.append(name)
        if re.search(r'식용유|콩기름|대두유|올리브유|올리브오일|포도씨유|카놀라유|현미유|튀김기름',name):
            totals['oil'] += value
        elif category == 'water':
            totals['water'] += value
        elif category == 'drygrain':
            # Already soaked grains contain water; do not expand them twice.
            totals['grain'] += value * (1.6 if '불린' in name else 2.4)
        elif category == 'drynoodle':
            totals['noodle'] += value * 2.0
        elif category == 'protein':
            if re.search(r'꼬막|바지락|모시조개|홍합|조개',name) and not re.search(r'살|깐|손질',name):
                value *= .25
            totals['protein'] += value
        else:
            totals['solid'] += value
    method = str(row.get('method') or '')
    cooked = method not in ('','기타') and not re.search(r'무침|생채|샐러드|피클|김치|장아찌|주스|스무디',row['name'])
    solid_factor = .9 if cooked else 1.0
    protein_factor = .8 if cooked else 1.0
    # Grain/noodle expansion includes absorbed water. Drained cooking water is
    # not part of the final plate; soups and drinks retain most of their liquid.
    water = totals['water'] * (.9 if dish in ('soup','drink') or re.search(r'죽$',row['name']) else 0)
    oil = min(totals['oil'],(totals['solid']+totals['protein'])*.08)
    total = totals['solid']*solid_factor + totals['protein']*protein_factor + totals['grain'] + totals['noodle'] + water + oil
    basis = 'ingredients_and_cooking_assumptions'
    confidence = 'medium'
    if missing or issues or total <= 0 or total / servings > 1500:
        total = default * servings
        basis, confidence = 'menu_type_assumption','low'
    elif converted or row.get('servings_status') in ('estimated','needs_review'):
        confidence = 'low'
    per = max(5,int(math.floor(total / servings / 5 + .5))*5)
    return {'status':'estimated','per_serving_g':per,'total_g':round(per*servings,1),
            'basis':basis,'confidence':confidence,'model_version':MODEL_VERSION,
            'missing_ingredients':missing,'unit_assumptions':converted,'issues':sorted(set(issues)),
            'notice':'실측값이 아닌 예측값이며 재료·조리 방법에 따라 달라집니다.'}


def review_issues(row):
    """Unresolved input issues stay visible and cannot enable automatic ranking."""
    issues = []
    if '불일치' in str((row.get('cooking') or {}).get('재료검증상태','')):
        issues.append('source_ingredient_mismatch')
    if row['name'].count(',') >= 3:
        issues.append('multiple_dishes_in_one_recipe')
    for line in row.get('lines',[]):
        name = str(line[0] or '')
        if positive(line[3]) and positive(row.get('servings')) and float(line[3])/float(row['servings'])>1500 and group(name) not in ('water','seasoning'):
            issues.append('source_weight_conflict')
        if re.search(r'[0-9]+\s*(?:개|g|kg).*?[가-힣]+',name) and row['name'] not in ('오색볶음면','두가지묵샐러드','굴짬뽕'):
            issues.append('ingredient_parsing_review')
        if (group(name) in ('drygrain','starch','drynoodle','wetnoodle','flour') and grams(line)[0]==0
                and not re.search(r'양념|빵가루|스프',name) and row['name'] not in ('녹담밥','오징어김밥','피자맛 호빵 아이들이 넘 좋아해','웰빙간식 콩피자')):
            issues.append('core_quantity_missing')
    return sorted(set(issues))


def display_fields(row):
    """Read only a small, validated public projection of stored predictions."""
    cooking = row.get('cooking') or {}
    if isinstance(cooking,str):
        try: cooking=json.loads(cooking)
        except (ValueError,TypeError): cooking={}
    if not isinstance(cooking,dict): cooking={}
    review = cooking.get('인분추정') or {}
    prediction = cooking.get('중량추정') or {}
    if not isinstance(review,dict): review={}
    if not isinstance(prediction,dict): prediction={}
    status = review.get('status')
    if cooking.get('인분검토필요'):
        status = 'needs_review'
    return {'servings':positive(row.get('servings')),
            'servings_status':status if status in ('estimated','source_confirmed','needs_review') else 'published',
            'estimated_weight_per_serving_g':positive(prediction.get('per_serving_g')) if prediction.get('status')=='estimated' else None,
            'weight_estimate_status':'estimated' if prediction.get('status')=='estimated' and positive(prediction.get('per_serving_g')) else 'unavailable',
            'weight_estimate_confidence':prediction.get('confidence') if prediction.get('confidence') in ('low','medium') else None,
            'weight_estimate_basis':prediction.get('basis') if prediction.get('basis') in ('menu_type_assumption','ingredients_and_cooking_assumptions') else None}
