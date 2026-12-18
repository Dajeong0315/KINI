"""Retain original units and provenance; density and package size are never guessed."""
import json
import math
from pathlib import Path

from .quantity_models import PackageCapacity

SI = {'g':('g',1), 'kg':('g',1000), 'ml':('ml',1), 'mL':('ml',1), 'L':('ml',1000), 'l':('ml',1000)}


def catalog_unit_rules(rows, unit):
    """Read old per-unit rows and the current compact catalog representation."""
    for row in rows:
        payload = row['source_payload'] or {}
        if isinstance(payload, str):
            payload = json.loads(payload)
        rule = payload.get('unit_rules', {}).get(unit)
        if rule is not None:
            yield rule
        elif row['unit_name'] == unit:
            yield row


def catalog_mass_factor(rules):
    """Return g per unit only for an unambiguous, unconditional catalog match."""
    from .lg_kini_repository import number, obj
    factors = set()
    for rule in rules:
        if obj(rule['source_payload']).get('required_pattern'):
            continue
        grams, basis = number(rule['grams']), number(rule['basis_quantity'])
        if grams and basis and math.isfinite(grams / basis):
            factors.add(grams / basis)
    return next(iter(factors)) if len(factors) == 1 else None


def convert_quantity(db, quantity, unit, ingredient_id=None, *, package_capacity=None,
                     input_status='EXACT', preparation_state='raw'):
    if isinstance(quantity,bool) or not isinstance(quantity,(int,float)) or not math.isfinite(quantity) or not 0 <= quantity <= 1000000:
        raise ValueError('수량이 올바르지 않습니다.')
    if input_status not in {'EXACT','USER_ESTIMATED'} or preparation_state not in {'raw','cooked','unknown'}:
        raise ValueError('수량 출처와 식품 상태를 확인해 주세요.')
    if not isinstance(unit,str) or not 1 <= len(unit.strip()) <= 20: raise ValueError('단위를 확인해 주세요.')
    unit=unit.strip()
    result={'status':'needs_confirmation','original_quantity':quantity,'original_unit':unit,
        'input_status':input_status,'quantity':None,'unit':None,'quantity_g':None,
        'quantity_status':'UNKNOWN','conversion_source':None,'source_reference':None,'source_version':None,'assumptions':[],
        'warning':'환산 근거가 없어 원래 수량·단위를 유지합니다. 사용량에 따른 영양 계산은 대기합니다.'}

    def converted(amount,target,source,reference,estimated=False,assumptions=(),version=None):
        if not math.isfinite(amount) or amount < 0: return result
        status='SYSTEM_ESTIMATED' if estimated else input_status
        return {**result,'status':'converted','quantity':amount,'unit':target,
            'quantity_g':amount if target=='g' else None,'quantity_status':status,
            'conversion_source':source,'source_reference':reference,'source_version':version,'assumptions':list(assumptions),
            'warning':'일반 환산 기준에 따른 추정량입니다.' if estimated else
                '사용자가 추정한 수량으로 환산한 값입니다.' if input_status=='USER_ESTIMATED' else
                '영양 기준이 g인 식품에는 밀도 근거 없이 적용하지 않습니다.' if target=='ml' else None}

    if unit in SI:
        target,factor=SI[unit]
        return converted(quantity*factor,target,'si','metric_units')
    if package_capacity is not None:
        capacity=PackageCapacity.model_validate(package_capacity).model_dump()
        if unit==capacity['per_unit']:
            target,factor=SI[capacity['unit']]
            return converted(quantity*capacity['amount']*factor,target,'confirmed_package',capacity['source'])
    from .lg_kini_repository import enabled
    if enabled():
        rows=db.execute('''SELECT basis_quantity,grams,unit_name,source_payload FROM public.ingredient_conversions
            WHERE ingredient_id=?''',(ingredient_id,)).fetchall() if ingredient_id else []
        factor = catalog_mass_factor(catalog_unit_rules(rows, unit))
        if factor is not None:
            return converted(quantity*factor,'g','ingredient_reference','public.ingredient_conversions',True,
                ('DB의 재료별 일반 환산이며 개별 식재료의 실측 중량이 아닙니다.',))
        return result
    rows=db.execute("SELECT factor,confidence,note,source_type FROM unit_conversions WHERE ingredient_id=? AND from_unit=? AND to_unit='g' AND source_type IN ('official_imported','verified_product')",(ingredient_id,unit)).fetchall() if ingredient_id is not None else []
    factors={row['factor'] for row in rows if row['factor'] is not None and math.isfinite(row['factor']) and row['factor']>0
        and row['confidence'] is not None and math.isfinite(row['confidence']) and .95<=row['confidence']<=1}
    if len(factors)>1:
        return {**result,'warning':'환산 근거가 서로 달라 원래 단위를 유지합니다. 실제 사용량을 확인해 주세요.'}
    if factors:
        return converted(quantity*next(iter(factors)),'g','ingredient_reference','unit_conversions',True,
            ('재료별 일반 기준이며 개별 제품의 실측값이 아닙니다.',))
    if ingredient_id is not None and preparation_state=='raw':
        item=db.execute('SELECT name,canonical_name FROM ingredients WHERE id=? AND active=TRUE',(ingredient_id,)).fetchone()
        if item:
            name=item['canonical_name'] or item['name']
            reference=json.loads((Path(__file__).resolve().parents[2]/'app/config/general_quantity_references.json').read_text(encoding='utf-8'))
            matched=[r for r in reference['rows'] if r['ingredient']==name and r['unit']==unit]
            if len(matched)==1:
                row=matched[0]
                return converted(quantity*row['grams'],'g','general_reference',reference['source_url'],True,(row['assumption'],),reference['version'])
    return result
