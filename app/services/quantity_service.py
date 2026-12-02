"""Household-scoped conversion and usage nutrition, without stock/meal side effects."""
import json
import math

from .unit_conversion import convert_quantity
from .quantity_models import PackageCapacity
from .recommendation_provider import RecommendationNutritionProvider
from .public_catalog import PublicRecordMissing
from .integrations.cache import CacheUnavailable

NUTRIENTS=('energy_kcal','protein_g','carbohydrate_g','fat_g','sodium_mg','sugar_g')


def item_for(db, household_id, item_id, *, lock=False):
    suffix=' FOR UPDATE' if lock and getattr(db,'is_postgres',False) else ''
    row=db.execute('SELECT * FROM inventory_items WHERE household_id=? AND id=?'+suffix,(household_id,item_id)).fetchone()
    if not row:raise LookupError('재고를 찾을 수 없습니다.')
    return dict(row)


def details(item):
    data=json.loads(item.get('quantity_details_json') or '{}')
    if not isinstance(data,dict):raise ValueError('재고 수량 정보를 확인해 주세요.')
    if data.get('package_capacity'):
        data['package_capacity']=PackageCapacity.model_validate(data['package_capacity']).model_dump()
    return data


def conversion_for(db, item, obj):
    return convert_quantity(db,obj.quantity,obj.unit,item['ingredient_id'],
        package_capacity=obj.package_capacity.model_dump() if obj.package_capacity else details(item).get('package_capacity'),
        input_status=obj.input_status,preparation_state=obj.preparation_state)


def usage_nutrition(db, ingredient_id, conversion):
    values=dict.fromkeys(NUTRIENTS);reason=None;source=None
    provider=RecommendationNutritionProvider()
    if conversion['quantity'] is None:
        reason='quantity_conversion_missing'
    else:
        catalog=provider.catalog
        if hasattr(catalog,'ingredient_link'):
            link=catalog.ingredient_link(db,ingredient_id)
            if link:
                try:food=catalog.read(db,'mfds_nutrition','food',link['food_id']).item
                except (PublicRecordMissing,CacheUnavailable):food=None
                if food and food['release_id']==str(link['release_id']) and food['name']==link['expected_name']:
                    source={'provider':'catalog_published','food_id':food['external_id'],'release_id':food['release_id'],
                        'basis_amount':food['basis_amount'],'basis_unit':food['basis_unit']}
                    facts=food['nutrients']
        else:
            from .recommendation_repository import ingredient_nutrition_row
            row=ingredient_nutrition_row(db,ingredient_id)
            record=provider.get(db,ingredient_id,row) if row else None
            if record:
                source={'provider':record.source,'basis_amount':record.values.get('basis_amount_g',row['basis_amount_g']),'basis_unit':'g'}
                facts=record.values
        if not source:reason='reviewed_nutrition_link_missing'
        elif source['basis_unit'] != conversion['unit']:reason='nutrition_basis_unit_mismatch'
        else:
            basis=source['basis_amount']
            if not isinstance(basis,(int,float)) or not math.isfinite(basis) or basis<=0:reason='nutrition_basis_missing'
            else:
                for n in NUTRIENTS:
                    value=facts.get(n)
                    if isinstance(value,(int,float)) and not isinstance(value,bool) and math.isfinite(value) and value>=0:
                        amount=value*conversion['quantity']/basis
                        if math.isfinite(amount):values[n]=round(amount,4)
    pending=[n for n,v in values.items() if v is None]
    quality=conversion['quantity_status']
    return {'nutrition_per_usage':values,'nutrition_status':'pending' if len(pending)==len(NUTRIENTS) else
        'partially_available' if pending else 'calculated',
        'nutrition_is_estimated':quality in {'USER_ESTIMATED','SYSTEM_ESTIMATED'},
        'nutrition_pending_reason':reason or ('nutrient_values_missing' if pending else None),
        'pending_nutrients':pending,'nutrition_source':source,
        'message':'사용량에 따른 영양 계산 대기: 환산량·영양 식품 연결·기준 단위를 확인해 주세요.' if len(pending)==len(NUTRIENTS) else
            '데모 자료로 계산한 예시 영양입니다.' if source and source['provider']=='demo' else
            '환산한 사용량 기준의 추정 영양입니다.' if quality in {'USER_ESTIMATED','SYSTEM_ESTIMATED'} else '입력한 사용량 기준 영양입니다.'}


def preview(db, household_id, obj):
    item=item_for(db,household_id,obj.inventory_item_id)
    converted=conversion_for(db,item,obj)
    return {'inventory_item_id':item['id'],'conversion':converted,
        **usage_nutrition(db,item['ingredient_id'],converted),'persisted':False,'can_auto_apply':False,
        'capacity_storage_available':'quantity_details_json' in item}


def confirm_capacity(db, household_id, item_id, obj):
    item=item_for(db,household_id,item_id)
    if 'quantity_details_json' not in item:
        return {'status':'capacity_storage_pending','code':'quantity_storage_not_ready',
            'inventory_item_id':item_id,'stock_quantity_unchanged':True,'persisted':False,
            'message':'제품 용량 저장은 DB 준비 후 사용할 수 있습니다. 입력한 용량으로 이번 환산·영양 미리보기는 사용할 수 있습니다.'}
    item=item_for(db,household_id,item_id,lock=True)
    data=details(item);data['package_capacity']=obj.package_capacity.model_dump()
    # Keep original quantity/unit and stock balance unchanged. Capacity is a
    # separately confirmed measurement, never an implicit new stock receipt.
    db.execute('UPDATE inventory_items SET quantity_details_json=? WHERE id=? AND household_id=?',
        (json.dumps(data,ensure_ascii=False),item_id,household_id))
    return {'inventory_item_id':item_id,'package_capacity':data['package_capacity'],'stock_quantity_unchanged':True}
