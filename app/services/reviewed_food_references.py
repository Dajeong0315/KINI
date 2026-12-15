"""Exact public food references, selected per cooking plan, never master writes."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import re
from .lg_kini_repository import nutrients

REGISTRY = Path(__file__).resolve().parents[1] / 'config/reviewed_food_references.json'


class FoodIdentityRequired(ValueError):
    def __init__(self, questions):
        super().__init__('실제 식품 종류·제품만 짧게 확인해 주세요.')
        self.questions = questions


def validate_choices(value):
    if value is None:return {}
    if (not isinstance(value,dict) or len(value)>100 or any(
            not isinstance(k,str) or not 1<=len(k)<=160 or not isinstance(v,str)
            or not re.fullmatch(r'[a-z0-9][a-z0-9_-]{0,99}',v) for k,v in value.items())):
        raise ValueError('식품 종류·제품 선택 형식을 확인해 주세요.')
    return dict(value)


def records():
    data = json.loads(REGISTRY.read_text(encoding='utf-8'))
    if data.get('schema_version') != 'reviewed-food-reference-v1':
        raise ValueError('Invalid food reference registry')
    result = []
    seen = set()
    for row in data['references']:
        if row['code'] in seen or not re.fullmatch(r'[a-z0-9][a-z0-9_-]{0,99}', row['code']):
            raise ValueError('Invalid food reference code')
        seen.add(row['code'])
        if (not row['source_url'].startswith('https://') or not row['checked_on'] or
                not re.fullmatch('[a-f0-9]{64}', row['source_sha256'])):
            raise ValueError('Unverified food reference source')
        facts = row.get('nutrition')
        if facts is not None:
            values, basis, unit = nutrients(facts)
            if not basis or basis <= 0 or unit != 'g' or any(values[k] is None or values[k]<0 for k in (
                    'energy_kcal','protein_g','carbohydrate_g','fat_g','sodium_mg')):
                raise ValueError('Incomplete reference nutrition')
        result.append(row)
    return result


def policy_digest():
    return hashlib.sha256(REGISTRY.read_bytes()).hexdigest()


def options(row):
    key = re.sub(r'\s+', '', row['name'])
    return [r for r in records() if key in r['ingredient_labels']]


def question(row, choices):
    return {'ingredient_id':row['id'], 'name':row['name'],
        'question':row['name']+'에 적용할 제품 자료를 선택해 주세요.',
        'options':[{'code':r['code'],'name':r['name'],'source_url':r['source_url'],
                    'limits':r['limits'],'usage':r.get('usage')} for r in choices]}


def apply(row, reference):
    result = {k:deepcopy(v) for k,v in row.items() if k in {'id','name','category','nutrition','details','storage_type'}}
    # Brand/form selection cannot inherit the generic ingredient's nutrients.
    result['nutrition'] = reference.get('nutrition') or {}
    result['_food_reference'] = {'food_id':reference['external_id'],
        'release_id':reference['source_revision'], 'name':reference['name'],
        'food_form':reference['name'], 'source':reference['source'],
        'reference_code':reference['code'], 'source_url':reference['source_url'],
        'source_sha256':reference['source_sha256'], 'limits':reference['limits']}
    if reference.get('usage'):result['_food_reference']['usage']=deepcopy(reference['usage'])
    if reference.get('source_snapshot_kind'):
        result['_food_reference']['source_snapshot_kind']=reference['source_snapshot_kind']
    if reference.get('nutrition_evidence'):
        result['_food_reference']['nutrition_evidence']=deepcopy(reference['nutrition_evidence'])
    result['details'] = {**(row['details'] if isinstance(row.get('details'),dict)
                           else json.loads(row.get('details') or '{}')),
                         'selected_food_reference':reference['code']}
    if reference.get('composition') is not None:
        result['details']['reviewed_product_composition'] = reference['composition']
    return result


def selected(row, code):
    reference = next((r for r in options(row) if r['code']==code),None)
    if reference is None:raise ValueError('현재 재료에 맞는 식품 종류·제품을 다시 선택해 주세요.')
    return apply(row,reference)


def verify_snapshot(row):
    """Selected public source must still match the plan's form and nutrient facts."""
    metadata = row.get('_food_reference')
    if not metadata or not metadata.get('reference_code'):return
    current = selected(row,metadata['reference_code'])
    details=row.get('details') or {}
    if isinstance(details,str):details=json.loads(details)
    if (current['_food_reference'] != metadata or current['nutrition'] != row['nutrition'] or
            current['details'].get('reviewed_product_composition')!=details.get('reviewed_product_composition') or
            current['details'].get('selected_food_reference')!=details.get('selected_food_reference')):
        raise ValueError('식품 참조 자료가 변경됐습니다. 변경 레시피를 다시 확인해 주세요.')
