"""Build an offline, source-backed conversion plan. Never connects to the DB.

Inputs: a catalog snapshot and the USDA SR Legacy April 2018 CSV ZIP.
Only explicitly reviewed exact Korean names are mapped; no substring matching.
"""
import argparse
import csv
import hashlib
import io
import json
import math
import zipfile
from collections import Counter
from pathlib import Path

BATCH = 'ingredient-conversions-20261208-v1'
USDA_ZIP = 'https://fdc.nal.usda.gov/fdc-datasets/FoodData_Central_sr_legacy_food_csv_2018-04.zip'
USDA_SHA256 = 'b80817294b8850530aaedf2e515c02593b1824f763a0ff356e5c2081643e6fd0'
FDA = 'https://www.fda.gov/food/nutrition-food-labeling-and-critical-foods/nutrition-information-raw-vegetables'
VOLUME_SOURCE = 'https://www.govinfo.gov/content/pkg/CFR-2024-title21-vol2/xhtml/CFR-2024-title21-vol2-part101.html'
# Name, USDA food_portion.id, count unit. Blank unit means level spoon volume.
# Asian pear, Korean peppers/squashes, packaged foods and generic mushrooms are
# deliberately excluded: species, cultivar, preparation or package is ambiguous.
PORTIONS = [
    ('마늘', '84480', '쪽'), ('표고버섯', '84500', '개'),
    ('바나나', '93515', '개'), ('아보카도', '89226', '개'),
    ('키위', '82567', '개'), ('라임', '82570', '개'),
    ('자두', '85735', '개'), ('파인애플', '84288', '개'),
    ('양상추', '84514', '통'), ('양상추', '84517', '장'),
    ('바질', '90125', '장'), ('바질잎', '90125', '장'),
    ('달걀노른자', '90045', '개'), ('달걀흰자', '90043', '개'),
    ('설탕', '85287', ''), ('꿀', '85265', ''),
    ('올리브유', '88667', ''), ('참기름', '87777', ''),
    ('포도씨유', '87806', ''), ('버터', '92512', ''),
    ('케첩', '83301', ''), ('옥수수전분', '85370', ''),
    ('밀가루', '85466', ''), ('생강', '84482', ''),
]
# FDA edible raw portions; quantities are preserved instead of rounding a ratio.
FDA_PORTIONS = [
    ('감자', '개', 1, 148, '중간 크기 생감자 가식부'),
    ('고구마', '개', 1, 130, '길이 약 13cm·지름 약 5cm 생고구마 가식부'),
    ('피망', '개', 1, 148, '중간 크기 bell pepper 생것 가식부'),
    ('파프리카', '개', 1, 148, '중간 크기 bell pepper 생것 가식부'),
    ('아스파라거스', '개', 5, 93, '생 아스파라거스 줄기 가식부'),
    ('아스파라거스', '줄기', 5, 93, '생 아스파라거스 줄기 가식부'),
    ('콜리플라워', '통', 1/6, 99, '중간 크기 생 콜리플라워 가식부'),
    ('셀러리', '줄기', 2, 110, '중간 크기 생 셀러리 가식부'),
]
SPOONS = {'tsp': [('작은술', 1), ('tsp', 1), ('ts', 1),
                  ('큰술', 3), ('tbsp', 3), ('Ts', 3)],
          'tbsp': [('큰술', 1), ('tbsp', 1), ('Ts', 1),
                   ('작은술', 1/3), ('tsp', 1/3), ('ts', 1/3)],
          'cup': [('큰술', 1/16), ('tbsp', 1/16), ('Ts', 1/16),
                  ('작은술', 1/48), ('tsp', 1/48), ('ts', 1/48)]}
LIQUID_NAMES = {'꿀', '올리브유', '참기름', '포도씨유'}


def read_usda(path):
    with zipfile.ZipFile(path) as archive:
        def read(name):
            member = next(n for n in archive.namelist() if n.endswith('/' + name + '.csv'))
            return list(csv.DictReader(io.StringIO(archive.read(member).decode('utf-8-sig'))))
        return ({r['fdc_id']: r for r in read('food')},
                {r['id']: r for r in read('food_portion')})


def build(snapshot, archive):
    foods, portions = read_usda(archive)
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    by_name = {}
    for row in snapshot['ingredients']:
        by_name.setdefault(row['name'], []).append(row)
    existing = {(r['ingredient_id'], r['unit_name']) for r in snapshot['conversions']}
    next_rule = {}
    for r in snapshot['conversions']:
        next_rule[r['ingredient_id']] = max(next_rule.get(r['ingredient_id'], 0), r['rule_no'])
    added = []

    def add(name, unit, quantity, grams, source):
        matches = by_name.get(name, [])
        if len(matches) != 1:
            raise ValueError(f'Exact, unique catalog match required: {name}')
        ingredient = matches[0]
        key = (ingredient['id'], unit)
        if key in existing:
            return
        if not all(math.isfinite(v) and v > 0 for v in (quantity, grams)):
            raise ValueError('Nonpositive/nonfinite conversion')
        existing.add(key)
        next_rule[ingredient['id']] = next_rule.get(ingredient['id'], 0) + 1
        payload = dict(source, batch_id=BATCH, 단위=unit, 기준수량=quantity,
                       중량_g=round(grams, 8), 추정=True, 기본값=True,
                       requires_confirmation=True,
                       scope='일반 참고 가식부 중량. 실제 크기·상태·계량도구 확인 필요. 포장 중량 아님.')
        added.append(dict(ingredient_id=ingredient['id'], rule_no=next_rule[ingredient['id']],
                          unit_name=unit, basis_quantity=quantity, grams=round(grams, 8),
                          is_estimated=True, is_default=True, source_payload=payload))

    for name, pid, unit in PORTIONS:
        p = portions[pid]
        food = foods[p['fdc_id']]
        source = dict(source_url=f"https://fdc.nal.usda.gov/food-details/{p['fdc_id']}/nutrients",
                      dataset_url=USDA_ZIP, dataset_sha256=digest,
                      fdc_id=p['fdc_id'], portion_id=pid,
                      food_description=food['description'], portion_description=p['modifier'],
                      source_amount=float(p['amount']), source_grams=float(p['gram_weight']),
                      checked_on='2026-12-08')
        amount, grams = float(p['amount']), float(p['gram_weight'])
        if unit:
            add(name, unit, amount, grams, source)
        else:
            kind = 'tsp' if p['modifier'].startswith('tsp') else 'tbsp' if p['modifier'] in ('tbsp', 'tablespoon') else 'cup' if p['modifier'] == 'cup' else None
            if kind is None:
                raise ValueError(f'Unreviewed spoon portion: {p}')
            source['volume_assumption'] = '수평 계량스푼 작은술 5mL·큰술 15mL; 미국 영양표시 cup 240mL. 일반 숟가락·한국식 200mL컵에는 적용하지 않음.'
            source['volume_source_url'] = VOLUME_SOURCE + '#section-101.9'
            if name == '생강':
                source['preparation_assumption'] = '잘게 썬 생강. 덩어리·톨에는 적용하지 않음.'
            for alias, multiplier in SPOONS[kind]:
                add(name, alias, amount, grams * multiplier, source)
            if name in LIQUID_NAMES:
                volume = {'tsp': 5, 'tbsp': 15, 'cup': 240}[kind]
                for alias in ('ml', 'mL'):
                    add(name, alias, amount * volume, grams, source)
    for name, unit, amount, grams, note in FDA_PORTIONS:
        add(name, unit, amount, grams,
            dict(source_url=FDA, portion_description=note, checked_on='2026-12-08'))
    # Water approximation already exists in this catalog. Reuse only for plain
    # water; never apply 1mL=1g to milk, alcohol, juice or oils as a blanket rule.
    water = next(r for r in snapshot['conversions'] if r['ingredient_id'] ==
                 'ingredient:kini:3558e19de4634b6415e56a7661abf709' and r['unit_name'] == 'ml')
    for name in ('물', '생수'):
        for unit, volume in [('ml', 1), ('mL', 1), ('큰술', 15), ('tbsp', 15),
                             ('Ts', 15), ('작은술', 5), ('tsp', 5), ('ts', 5)]:
            add(name, unit, 1, volume * float(water['grams']) / float(water['basis_quantity']),
                dict(source_reference='public.ingredient_conversions:물:ml:rule_no=1',
                     volume_source_url=VOLUME_SOURCE + '#section-101.9',
                     source_payload_original=water['source_payload'],
                     portion_description='기존 순수 물 1mL≈1g 추정 기준 재사용; 5/15mL 수평 계량스푼',
                     checked_on='2026-12-08'))
    audit = []
    for i in snapshot['ingredients']:
        rules = [r for r in snapshot['conversions'] + added if r['ingredient_id'] == i['id']]
        base = i['details']['기본단위']
        missing_usage = [u['unit'] for u in snapshot.get('usage', []) if u['ingredient_id'] == i['id']
                         and (i['id'], u['unit']) not in existing and u['unit'] not in ('ml', 'mL', 'L', 'l')]
        status = ('mass_unit_alternate_units_pending' if missing_usage else 'mass_unit_no_rule_needed') if base == 'g' else 'reference_available' if any(r['unit_name'] == base for r in rules) else 'needs_package_or_density_or_size'
        audit.append(dict(upper_id='TBL-LGK-014', ingredient_id=i['id'], name=i['name'], base_unit=base,
                          status=status, reference_units=','.join(sorted({r['unit_name'] for r in rules}))))
    pending = []
    for u in snapshot.get('usage', []):
        if (u['ingredient_id'], u['unit']) not in existing:
            item = next(i for i in snapshot['ingredients'] if i['id'] == u['ingredient_id'])
            pending.append(dict(u, upper_id='TBL-LGK-014', name=item['name'], reason='[확인 필요] 식품·형태·품종·크기·제품용량 또는 계량도구에 맞는 근거 미확보'))
    affected = {r['ingredient_id'] for r in added}
    return dict(batch_id=BATCH, dataset_sha256=digest, additions=added, audit=audit,
                expected_existing=snapshot['conversions'],
                expected_ingredients=[dict(id=i['id'], name=i['name'], details=i['details'])
                                      for i in snapshot['ingredients'] if i['id'] in affected],
                unresolved_recipe_units=pending,
                summary=dict(ingredients=len(audit), before=len(snapshot['conversions']),
                             added=len(added), after=len(snapshot['conversions'])+len(added),
                             affected_ingredients=len(affected),
                             newly_covered_ingredients=len(affected - {r['ingredient_id'] for r in snapshot['conversions']}),
                             base_status=dict(Counter(r['status'] for r in audit))))


def sql(plan):
    # Dollar tag is constant and checked so source data cannot escape the literal.
    payload = json.dumps(plan['additions'], ensure_ascii=False)
    expected = json.dumps(dict(conversions=plan['expected_existing'], ingredients=plan['expected_ingredients']), ensure_ascii=False)
    if '$conversions$' in payload or '$expected$' in expected:
        raise ValueError('SQL literal collision')
    return """BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';
LOCK TABLE public.ingredient_conversions IN SHARE ROW EXCLUSIVE MODE;
DO $guard$
DECLARE expected jsonb := $expected$""" + expected + """$expected$::jsonb;
BEGIN
 PERFORM 1 FROM public.ingredients WHERE id IN
   (SELECT value->>'id' FROM jsonb_array_elements(expected->'ingredients')) FOR UPDATE;
 IF (SELECT count(*) FROM public.ingredient_conversions) <> jsonb_array_length(expected->'conversions')
 OR EXISTS (SELECT 1 FROM jsonb_array_elements(expected->'conversions') e
   WHERE NOT EXISTS (SELECT 1 FROM public.ingredient_conversions c
                     WHERE to_jsonb(c)-'ingredient_name'=e-'ingredient_name'))
 OR EXISTS (SELECT 1 FROM jsonb_array_elements(expected->'ingredients') e
   WHERE NOT EXISTS (SELECT 1 FROM public.ingredients i WHERE i.id=e->>'id'
   AND i.name=e->>'name' AND i.details=e->'details')) THEN
   RAISE EXCEPTION 'Catalog changed after snapshot; rebuild plan before applying';
 END IF;
END $guard$;
WITH incoming AS (
 SELECT * FROM jsonb_populate_recordset(NULL::public.ingredient_conversions,
 $conversions$""" + payload + """$conversions$::jsonb)
), inserted AS (
 INSERT INTO public.ingredient_conversions
     (ingredient_id, rule_no, unit_name, basis_quantity, grams, is_estimated, is_default, source_payload)
 SELECT n.ingredient_id, n.rule_no, n.unit_name, n.basis_quantity, n.grams,
        n.is_estimated, n.is_default, n.source_payload
 FROM incoming n JOIN public.ingredients i ON i.id=n.ingredient_id
 WHERE NOT EXISTS (SELECT 1 FROM public.ingredient_conversions c
                   WHERE c.ingredient_id=n.ingredient_id AND c.unit_name=n.unit_name)
 RETURNING *
), grouped AS (
 SELECT ingredient_id,jsonb_agg(source_payload ORDER BY rule_no) AS rules FROM inserted GROUP BY 1
)
UPDATE public.ingredients i SET details=jsonb_set(i.details,'{중량환산}',
 COALESCE(i.details->'중량환산','[]'::jsonb)||g.rules)
FROM grouped g WHERE i.id=g.ingredient_id;
DO $verify$
BEGIN
 IF (SELECT count(*) FROM public.ingredient_conversions WHERE source_payload->>'batch_id'='""" + BATCH + """') <> """ + str(len(plan['additions'])) + """ THEN
   RAISE EXCEPTION 'Incomplete conversion batch';
 END IF;
END $verify$;
COMMIT;
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('snapshot', type=Path)
    parser.add_argument('usda_zip', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    if hashlib.sha256(args.usda_zip.read_bytes()).hexdigest() != USDA_SHA256:
        raise ValueError('Unexpected USDA archive hash; review dataset before using it')
    plan = build(json.loads(args.snapshot.read_text(encoding='utf-8')), args.usda_zip)
    args.output.mkdir(parents=True, exist_ok=True)
    (args.output/'plan.json').write_text(json.dumps(plan, ensure_ascii=False, indent=2), encoding='utf-8')
    (args.output/'apply.sql').write_text(sql(plan), encoding='utf-8')
    with (args.output/'audit.csv').open('w', encoding='utf-8-sig', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=list(plan['audit'][0]))
        writer.writeheader()
        writer.writerows(plan['audit'])
    print(json.dumps(plan['summary'], ensure_ascii=False))


if __name__ == '__main__':
    main()
