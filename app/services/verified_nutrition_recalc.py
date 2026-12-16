"""Complete pending nutrients from reviewed exact references, with atomic history."""
from .meal_storage import items_json
from .private_ids import new_resource_id, canonical_private_storage
from copy import deepcopy
from datetime import date
from decimal import Decimal
from hashlib import sha256
import json
import math
from uuid import uuid4
from .private_nonces import server_key

from .lg_kini_cooking import lock_account
from .lg_kini_cooking_review import legacy_recipe_estimate, NUTRITION_POLICY, LEGACY_NUTRITION_POLICY
from .lg_kini_repository import WEEK_NUTRIENTS, meal_snapshot, uid
from .lg_kini_external_nutrition import food_view, FOOD_SOURCES


def fingerprint(value):
    return sha256(json.dumps(value,sort_keys=True,ensure_ascii=False,separators=(',',':')).encode()).hexdigest()


def item_identity(item):
    # Nutrient completion itself must not invalidate a reviewed portion mapping.
    return fingerprint({k:v for k,v in item.items() if k not in ('nutrition','additional_nutrition','extra_nutrition')})


def consumed_amount(item,ref):
    """A profile-derived historical serving snapshot, never today's profile."""
    if ref.get('amount_source')=='profile_servings':
        estimate=item.get('estimate') or {}
        if (item.get('quantity_type')!='servings' or estimate.get('policy_version') not in {NUTRITION_POLICY,LEGACY_NUTRITION_POLICY}
                or ref['unit']!='g'):
            return None
        servings=item.get('quantity');per_serving=ref.get('per_serving_amount')
        if any(isinstance(v,bool) or not isinstance(v,(int,float)) or not math.isfinite(v) or v<=0
               for v in (servings,per_serving)):
            return None
        value=servings*per_serving
    elif ref.get('amount_source','reviewed_amount')=='reviewed_amount':value=ref.get('consumed_amount')
    else:return None
    if isinstance(value,bool) or not isinstance(value,(int,float)) or not math.isfinite(value) or not 0<value<=5000:
        return None
    return value


def reviewed_reference(repo,item,references):
    choices=[r for r in references if r['account_id']==repo.account_id and r['item_id']==item.get('id')
             and r['identity_sha256']==item_identity(item)]
    if len(choices)!=1:return None
    ref=choices[0]
    amount=consumed_amount(item,ref)
    if amount is None:return None
    if (not isinstance(ref.get('reviewed_by'),str) or not ref['reviewed_by'].strip()
            or not ref.get('reviewed_at') or ref['source_code'] not in FOOD_SOURCES or ref['unit'] not in ('g','ml')
            ):
        raise ValueError('검토된 섭취량과 근거를 확인해 주세요.')
    date.fromisoformat(ref['reviewed_at'])
    row=repo.db.execute("""SELECT f.*,a.source_code FROM public.foods f
        JOIN sources.active_data_releases a ON a.release_id=f.release_id
        JOIN sources.releases r ON r.id=a.release_id AND r.source_code=a.source_code
        JOIN sources.registry s ON s.code=a.source_code
        WHERE f.release_id=? AND f.external_id=? AND a.source_code=?
          AND r.status='published' AND s.rights_status='approved'""",
        (uid(ref['release_id']),ref['food_id'],ref['source_code'])).fetchone()
    if not row:return None
    if not math.isfinite(float(row['basis_amount'])) or float(row['basis_amount'])<=0:return None
    food=food_view(dict(row))
    if (food.get('basis_estimated') or food['name']!=ref['food_name'] or food['category']!=ref['food_category']
            or food['basis_unit']!=ref['unit'] or food['basis_amount']!=ref['basis_amount']):
        return None
    facts={}
    for n,v in food['nutrition'].items():
        if isinstance(v,(int,float)) and not isinstance(v,bool) and math.isfinite(v) and v>=0:
            scaled=float(Decimal(str(v))*Decimal(str(amount))/Decimal(str(food['basis_amount'])))
            if math.isfinite(scaled):facts[n]=scaled
    basis={k:ref[k] for k in ('source_code','release_id','food_id','food_name','food_category',
                              'unit','basis_amount','reviewed_by','reviewed_at')}
    basis.update(consumed_amount=amount,amount_source=ref.get('amount_source','reviewed_amount'))
    if ref.get('amount_source')=='profile_servings':
        basis.update(per_serving_amount=ref['per_serving_amount'],profile_servings_snapshot=item['quantity'],
                     amount_status='profile_estimated')
    return facts,basis


def complete_item(repo,item,references):
    result=deepcopy(item)
    source=reviewed_reference(repo,item,references)
    if not source:return result
    facts,basis=source
    snapshot=meal_snapshot(item['id'],item['name'],item['quantity'],item['quantity_type'],facts,
                           basis={'source':'reviewed_public_food','reference':basis})
    for n in WEEK_NUTRIENTS:
        field='additional_nutrition' if n=='fiber_g' else 'nutrition'
        previous=(item.get(field) or {}).get(n)
        replacement=snapshot[field][n]
        if (previous is None or previous.get('status')=='pending') and replacement['status']=='calculated':
            result.setdefault(field,{})[n]=replacement
    return result


def recalculate(repo,start,end,*,references=(),apply=False):
    if start>end or (end-start).days>366:raise ValueError('최대 367일을 선택해 주세요.')
    changed=0
    with repo.db:
        if apply:lock_account(repo)
        for row in repo.meals(str(start),str(end)):
            if row['status']!='confirmed':continue
            items=[complete_item(repo,legacy_recipe_estimate(repo,item),references) for item in row['items']]
            if items==row['items']:continue
            changed+=1
            if not apply:continue
            audit_id=str(uuid4())
            updated=repo.db.execute("""UPDATE kini_private.meals SET items=?::jsonb,revision=revision+1,
                save_request_key=?,payload_hash=?,updated_at=CURRENT_TIMESTAMP
                WHERE account_id=? AND id=? AND revision=? AND status='confirmed'""",
                (items_json(items),server_key(audit_id),fingerprint({'operation':audit_id,'items':items}),
                 repo.account_id,row['id'],row['revision']))
            if updated.rowcount!=1:raise ValueError('사용자가 수정한 기록은 재계산하지 않아요.')
            audit={'record_id':row['id'],'previous_revision':row['revision'],'applied_revision':row['revision']+1,
                   'previous_items':row['items'],'applied_sha256':fingerprint(items),
                   'previous_request_key':server_key(row['save_request_key']),
                   'previous_payload_hash':row['payload_hash'],
                   'policy':'fill_pending_only_v1'}
            repo.db.execute("""INSERT INTO kini_private.operation_logs
                (id,account_id,member_id,category,event_name,status,details)
                VALUES (?,?,?,'nutrition_recalc','nutrition_completed','success',?::jsonb)""",
                (new_resource_id(repo.db,'OL') if canonical_private_storage() else audit_id,repo.account_id,row['member_id'],json.dumps(audit)))
    return {'candidate_records':changed,'applied':apply,'policy':'fill_pending_only_v1'}


def restore(repo,audit_id,*,apply=False):
    with repo.db:
        if apply:lock_account(repo)
        row=repo.db.execute("""SELECT details,member_id FROM kini_private.operation_logs WHERE account_id=?
            AND id=? AND category='nutrition_recalc' AND event_name='nutrition_completed' AND status='success'""",
            (repo.account_id,uid(audit_id))).fetchone()
        if not row:raise ValueError('복구 이력을 찾지 못했어요.')
        from .lg_kini_repository import obj
        audit=obj(row['details'])
        current=repo.db.execute('SELECT items,revision FROM kini_private.meals WHERE account_id=? AND id=?',
                               (repo.account_id,audit['record_id'])).fetchone()
        if (not current or current['revision']!=audit['applied_revision']
                or fingerprint(obj(current['items'],list))!=audit['applied_sha256']):
            raise ValueError('재계산 후 변경된 기록은 과거 값으로 되돌리지 않아요.')
        if apply:
            restore_id=str(uuid4())
            result=repo.db.execute("""UPDATE kini_private.meals SET items=?::jsonb,revision=revision+1,
                save_request_key=?,payload_hash=?,updated_at=CURRENT_TIMESTAMP
                WHERE account_id=? AND id=? AND revision=?""",
                (items_json(audit['previous_items']),server_key(restore_id),fingerprint({'operation':restore_id,'items':audit['previous_items']}),
                 repo.account_id,audit['record_id'],current['revision']))
            if result.rowcount!=1:raise ValueError('기록이 변경됐어요.')
            repo.db.execute("""INSERT INTO kini_private.operation_logs
                (id,account_id,member_id,category,event_name,status,details)
                VALUES (?,?,?,'nutrition_recalc','nutrition_restored','success',?::jsonb)""",
                (new_resource_id(repo.db,'OL') if canonical_private_storage() else restore_id,repo.account_id,row['member_id'],json.dumps({'source_audit_id':uid(audit_id),
                 'record_id':audit['record_id'],'restored_revision':current['revision']+1})))
    return {'eligible':True,'applied':apply}
