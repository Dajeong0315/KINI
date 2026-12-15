"""Render a reviewed ingredient-unit batch from the official SR Legacy ZIP."""

import argparse
import hashlib
import json
from decimal import Decimal
from pathlib import Path

from build_ingredient_conversions import USDA_SHA256, USDA_ZIP, read_usda


BATCH = 'ingredient-reference-expansion-20261208'
RDA = 'https://www.nics.go.kr/food/kfi/hsMarinade/'
REGIONAL = 'https://www.nics.go.kr/food/kfi/tfSrch08/view?menuId=PS03520&tfcode='
MFDS = 'https://www.foodsafetykorea.go.kr/api/newDatasetDetail.do?svc_no=COOKRCP01'
MFDS_PORTIONS = 'https://www.foodsafetykorea.go.kr/upload/20150804/20150804111802_1438654682476.pdf#page=52'
MFDS_COOKBOOK = 'https://www.foodsafetykorea.go.kr/upload/20170417/20170417053825_1492418305244.pdf#page=78'
KOREAN_CUP = 'https://www.foodsafetykorea.go.kr/upload/20190401/20190401023441_1554096881164.pdf#page=9'
STANDARD = 'https://law.go.kr/LSW/flDownload.do?bylClsCd=200207&flSeq=155174483#page=84'
RICE = 'https://various.foodsafetykorea.go.kr/nq/ebook/adult/adult_balance.pdf#page=26'
VOLUMES = 'https://www.govinfo.gov/content/pkg/CFR-2024-title21-vol2/xhtml/CFR-2024-title21-vol2-part101.html'

# Name, portion ID, input measure, display condition. Source numbers are read
# from the ZIP. Volume measures below are derived from that item's source.
USDA = [
    ('양송이버섯', '84529', '개', '생 양송이 중간 크기'),
    ('양배추', '85796', '장', '생 양배추 중간 잎'),
    ('적양배추', '85804', '장', '생 적양배추 잎'),
    ('적양배추', '85805', '통', '생 적양배추 중간 크기'),
    ('복숭아', '85699', '개', '황도 중간 크기 가식부'),
    ('체리', '89256', '개', '생 단맛 체리 기준'),
    ('무화과', '91821', '개', '생 무화과 중간 크기'),
    ('살구', '89211', '개', '생 살구 가식부'),
    ('망고', '85652', '개', '생 망고 껍질과 씨 제외'),
    ('파파야', '85694', '개', '생 파파야 작은 크기'),
    ('석류', '84310', '개', '지름 약 10cm 생 석류 가식부'),
    ('귤', '84249', '개', '중간 크기 생 감귤 참고'),
    ('자몽', '91840', '개', '중간 크기 생 자몽 가식부'),
    ('비트', '84326', '개', '지름 약 5cm 생 비트'),
    ('오크라', '84554', '개', '길이 약 7.6cm 생 꼬투리'),
    ('로메인', '84509', '통', '생 로메인 한 포기'),
    ('팽이버섯', '84759', '가닥', '중간 크기 생 팽이 한 가닥, 봉지 용량 아님'),
    ('시금치', '83134', '장', '생 시금치 한 잎'),
    ('토마토', '86687', '슬라이스', '중간 크기 토마토를 약 6mm로 썬 한 장'),
    ('노랑파프리카', '84762', '개', '길이 약 9.5cm의 큰 생 노랑 파프리카'),
    ('아몬드', '86868', '알', '껍데기 없는 통 아몬드'),
    ('잣', '86917', '알', '껍데기 없는 말린 잣'),
    ('잣', '86915', '건식', '말린 잣을 평평하게 담은 계량'),
    ('호두', '86206', '반쪽', '잉글리시 호두 알맹이 반쪽'),
    ('호박씨', '86847', '건식', '껍질 없는 말린 호박씨'),
    ('해바라기씨', '86856', '건식', '껍질 없는 말린 해바라기씨'),
    ('찹쌀', '83933', '건식', '생 찹쌀, 불린 쌀 제외'),
    ('쌀', '84019', '건식', '생 단립종 백미, 불린 쌀 제외'),
    ('설탕', '85288', '컵만', '백설탕을 평평하게 담은 계량'),
    ('밀가루', '85466', '컵만', '다목적 밀가루를 눌러 담지 않은 계량'),
    ('우유', '90101', '액체', '전지우유 참고, 포장 용량 제외'),
    ('생크림', '87433', '액체', '휘핑하기 전 액상 생크림'),
    ('간장', '94070', '부피', '일반 양조간장, 국간장과 저염 간장 제외'),
    ('간장', '94068', '큰술', '일반 양조간장, 국간장과 저염 간장 제외'),
    ('간장', '94069', '작은술', '일반 양조간장, 국간장과 저염 간장 제외'),
    ('저염간장', '90679', '부피', '저염 양조간장 참고'),
    ('저염간장', '90677', '큰술', '저염 양조간장 참고'),
    ('저염간장', '90678', '작은술', '저염 양조간장 참고'),
    ('식초', '90137', '부피', '일반 증류 식초 참고, 농축식초 제외'),
    ('식초', '90136', '큰술', '일반 증류 식초 참고, 농축식초 제외'),
    ('식초', '90138', '작은술', '일반 증류 식초 참고, 농축식초 제외'),
    ('참깨', '86136', '계량스푼', '말린 통참깨, 볶거나 빻은 깨소금 제외'),
    ('레몬즙', '81887', '액체', '생 레몬즙'),
    ('굴 소스', '94524', '액체', '일반 굴 소스 참고'),
    ('콩기름', '88661', '액체', '일반 대두유'),
    ('해바라기유', '87797', '액체', '일반 해바라기씨유'),
    ('땅콩기름', '88658', '액체', '일반 땅콩기름'),
    ('코코넛유', '88664', '액체', '액상 코코넛유'),
    ('식용유', '87809', '액체', '일반 액상 식물성 기름 참고, 옥수수유 표본'),
    ('마요네즈', '87758', '계량스푼', '일반 전지 마요네즈'),
    ('카레가루', '87546', '작은술', '무첨가 카레 향신료 가루, 전분 혼합 제품 제외'),
    ('카레가루', '87547', '큰술', '무첨가 카레 향신료 가루, 전분 혼합 제품 제외'),
    ('계피가루', '88430', '계량스푼', '곱게 간 계피'),
    ('강황가루', '90123', '작은술', '곱게 간 강황'),
    ('강황가루', '90124', '큰술', '곱게 간 강황'),
    ('마늘가루', '88439', '작은술', '곱게 간 건조 마늘'),
    ('마늘가루', '88440', '큰술', '곱게 간 건조 마늘'),
    ('생강가루', '87550', '작은술', '곱게 간 건조 생강'),
    ('생강가루', '87551', '큰술', '곱게 간 건조 생강'),
    ('후추', '87560', '작은술', '곱게 간 흑후추'),
    ('후추', '87561', '큰술', '곱게 간 흑후추'),
    ('청주', '81830', '액체', '발효 쌀술 sake 참고, 증류주·가당 맛술 제외'),
    ('소금', '92594', '작은술', '고운 정제 소금 기준, 굵은 천일염·함초소금 제외'),
    ('소금', '92595', '큰술', '고운 정제 소금 기준, 굵은 천일염·함초소금 제외'),
]


def rule(name, unit, quantity, grams, url, condition, **extra):
    return dict(name=name, unit=unit, basis_quantity=str(quantity), grams=str(grams),
                source_url=url, condition=condition, **extra)


def reviewed_rules(archive):
    foods, portions = read_usda(archive)
    rows = []
    measures = {'작은술': 5, '큰술': 15, '컵': 200, 'ml': 1}
    for name, pid, unit, condition in USDA:
        portion = portions[pid]
        fdc = portion['fdc_id']
        amount, grams = Decimal(portion['amount']), Decimal(portion['gram_weight'])
        modifier = portion['modifier']
        url = f'https://fdc.nal.usda.gov/food-details/{fdc}/nutrients'
        extra = dict(fdc_id=fdc, portion_id=pid, food_description=foods[fdc]['description'],
                     portion_description=modifier, original_quantity=str(amount),
                     original_grams=str(grams), dataset_url=USDA_ZIP, dataset_sha256=USDA_SHA256)
        if unit in {'건식', '액체', '계량스푼', '컵만', '부피'}:
            source_measure = 240 if modifier.startswith('cup') else 30 if modifier == 'fl oz' else 15 if modifier in ('tbsp', 'tablespoon') else None
            if source_measure is None or amount != 1:
                raise ValueError(f'Unsupported source measure for {pid}: {modifier}')
            targets = {'건식': ('작은술', '큰술', '컵'), '액체': ('ml', '작은술', '큰술', '컵'),
                       '계량스푼': ('작은술', '큰술'), '컵만': ('컵',), '부피': ('ml', '컵')}[unit]
            for target in targets:
                # Keep the exact source mass at a volume expressed in units of
                # the target measure where the reference amount divides exactly.
                if target == '컵':
                    quantity, weight = 1, round(grams * 200 / source_measure, 4)
                else:
                    quantity, weight = Decimal(source_measure) / measures[target], grams
                rows.append(rule(name, target, quantity, weight, url, condition,
                                 measure_source=KOREAN_CUP if target == '컵' else VOLUMES,
                                 target_volume_ml=measures[target], **extra))
        elif name == '호두':
            rows.append(rule(name, unit, 14, grams, url, condition, **extra))
        elif name == '자몽':
            rows.append(rule(name, unit, '0.5', grams, url, condition, **extra))
        else:
            rows.append(rule(name, unit, amount, grams, url, condition, **extra))

    def add(name, unit, qty, g, url, condition, **extra):
        rows.append(rule(name, unit, qty, g, url, condition, **extra))

    def spoon(name, g, url, condition, **extra):
        add(name, '큰술', 1, g, url, condition, **extra)
        add(name, '작은술', 3, g, url, condition, **extra)

    spoon('고추장', '19.36', RDA+'redPepper?menuId=PS03541', '고추장 단품 71g / 3⅔큰술 환산')
    spoon('고춧가루', 7, RDA+'redPepper?menuId=PS03541', '고운 고춧가루 14g / 2큰술')
    spoon('된장', '18.8', RDA+'soybean', '된장 단품 94g / 5큰술 환산')
    spoon('마늘', '10.4', RDA+'redPepper?menuId=PS03541', '다진 마늘 26g / 2½큰술',
          required_pattern='다진|다지|곱게 간')
    spoon('파', '8.8', RDA+'soybean', '다진 파 22g / 2½큰술',
          required_pattern='다진|다지')
    add('깨소금', '작은술', 1, 2, RDA+'soybean', '볶아 빻은 깨소금 4g / 2작은술')
    add('깨소금', '큰술', 1, 6, RDA+'soybean', '볶아 빻은 깨소금 1작은술 2g, 3배')
    spoon('물엿', 20, REGIONAL+'90841', '일반 물엿 10g / ½큰술')
    spoon('국간장', 16, REGIONAL+'90739', '국간장 8g / ½큰술')
    add('들기름', '작은술', 1, 4, REGIONAL+'90739', '들기름 2g / ½작은술')
    add('들기름', '큰술', 1, 12, REGIONAL+'90739', '들기름 ½작은술 2g, 6배')
    for unit, size in [('ml',1),('컵',200)]:
        for name in ['물','생수']:
            add(name, unit, 1, size, KOREAN_CUP, '상온 순수 물, 1mL≈1g 및 국내 계량컵 200mL')
    add('대파', '뿌리', 1, 35, REGIONAL+'91038', '손질해 조리에 넣는 보통 크기 대파 1뿌리 참고')
    add('대파', '대', 1, 35, REGIONAL+'91876', '대파 한 줄기 기준, 1단 및 길이 표기 제외')
    add('들깻잎', '장', 5, 10, REGIONAL+'91876', '생 들깻잎 10g / 5장')
    add('홍고추', '개', 5, 80, REGIONAL+'90787', '생 붉은 고추 80g / 5개')
    add('풋고추', '개', 30, 400, REGIONAL+'89560', '생 풋고추 400g / 30개')
    add('청양고추', '개', 1, 10, MFDS_COOKBOOK,
        '조리 예시의 청양고추 10g / 1개')
    add('애호박', '개', '0.25', 100, REGIONAL+'90739', '국내 생 애호박 조리 예시 100g / ¼개')
    add('새송이버섯', '개', 1, '67.5', STANDARD, '중간 크기 M 45g 이상 90g 미만의 범위 중간값',
        min_grams=45, max_grams_exclusive=90)
    add('배', '개', 1, 370, REGIONAL+'90476', '국내 생 배 조리 예시')
    add('마늘', '통', 1, 30, REGIONAL+'90476', '통마늘 한 통의 조리 예시')
    add('대추', '알', 8, 20, REGIONAL+'90476', '장김치 조리 예시의 작은 건대추',
        required_pattern='건대추|말린|건조')
    add('밤', '개', 5, 50, REGIONAL+'89560', '깐 밤의 조리 예시')
    add('생강', '쪽', 5, 20, REGIONAL+'90787', '조리용으로 나눈 생강 한 쪽의 참고 분량')
    add('밥', '공기', 1, 210, RICE, '식약처의 백미밥 1공기 참고량')
    add('치즈', '장', 1, 20, MFDS_PORTIONS, '얇게 자른 슬라이스 치즈 급식 기준')
    add('요거트', '컵', '0.5', 100, MFDS_PORTIONS, '플레인 호상형 요구르트, 액상 제외',
        target_volume_ml=200)
    spoon('요거트', 15, MFDS_COOKBOOK, '플레인 호상형 요구르트 45g / 3큰술, 액상 제외')
    spoon('올리고당', 15, MFDS_COOKBOOK, '조리 예시의 일반 올리고당 시럽 15g / 1큰술')
    add('방울토마토', '개', 4, 40, MFDS, 'COOKRCP01 92번의 생 방울토마토 조리 예시')
    add('부추', '줄기', 1, 2, MFDS, 'COOKRCP01 92번의 부추 줄기 조리 예시')
    add('매실액', '큰술', 1, 15, MFDS, 'COOKRCP01 92번의 매실액 40g / 2⅔큰술')
    add('생강즙', '작은술', 1, 5, MFDS, 'COOKRCP01 92번의 생강즙 조리 예시')
    add('빵가루', '큰술', 1, 12, MFDS, 'COOKRCP01 92번의 빵가루 조리 예시, 입자와 수분에 따라 차이')
    keys = [(r['name'], r['unit']) for r in rows]
    if len(set(keys)) != len(keys) or any(Decimal(r[field]) <= 0 for r in rows for field in ('basis_quantity', 'grams')):
        raise ValueError('Invalid or duplicate reviewed rule')
    return rows


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('archive', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    if hashlib.sha256(args.archive.read_bytes()).hexdigest() != USDA_SHA256:
        raise ValueError('Unexpected USDA archive digest')
    rows = reviewed_rules(args.archive)
    payload = json.dumps(rows, ensure_ascii=False, separators=(',', ':'))
    if '$reference_batch$' in payload:
        raise ValueError('SQL literal collision')
    template = Path(__file__).resolve().parents[1] / 'deploy/lg-kini-greenfield/manual/ingredient_reference_expansion.sql'
    args.output.write_text(template.read_text(encoding='utf8').replace(
        '/* reviewed reference JSON */', '$reference_batch$'+payload+'$reference_batch$'), encoding='utf8')
    print(f'{len(rows)} reviewed measures for {len({r["name"] for r in rows})} ingredients')
