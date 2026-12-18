"""Confirmed household-scoped deletion using existing tables and privileges.

No migrations, grants, elevated connection or automatic inventory restoration.
Confirmation tokens contain identifiers and digests only, never record contents.
"""
import hashlib
import json
from contextlib import contextmanager
from decimal import Decimal
from uuid import uuid4

from itsdangerous import BadSignature, SignatureExpired

from .lg_kini_ids import entity_id
from .lg_kini_repository import obj, uid
from .lg_kini_cooking import lock_account
from .cooking_storage import compact_storage, decode_row, update_ingredients, UNMEASURED
from .private_ids import private_id, inventory_event_id, canonical_private_storage
from .private_nonces import runtime_key, server_key

STATE = 'private_deletion_v1'
TABLES = ('members','meals','recommendations','cooking_sessions','inventory_items',
          'inventory_events','operation_logs','fridges','external_meals',
          'external_meal_members','conversation_sessions','conversation_turns',
          'conversation_messages','ai_preference_analysis')


class DeletionError(Exception):
    def __init__(self, code, status=409):
        self.code, self.status = code, status


def digest(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,ensure_ascii=False,
        separators=(',',':'),default=str).encode()).hexdigest()


def settings(repo):
    pending=getattr(repo,'_pending_deletion_settings',None)
    if pending is not None: return pending['value']
    row=repo.db.execute('SELECT settings FROM kini_private.accounts WHERE id=?',
                        (repo.account_id,)).fetchone()
    if not row: raise DeletionError('account_deleted',401)
    return obj(row['settings'])


def save_settings(repo, value):
    value = storage_settings(value)
    pending=getattr(repo,'_pending_deletion_settings',None)
    if pending is not None:
        pending.update(value=value,dirty=True)
        return
    repo.db.execute('UPDATE kini_private.accounts SET settings=?::jsonb,updated_at=CURRENT_TIMESTAMP WHERE id=?',
                    (json.dumps(value,ensure_ascii=False),repo.account_id))


def storage_settings(value):
    """Only deletion request tombstones encode; signed previews are never edited."""
    value = obj(value)
    if STATE in value:
        state = obj(value[STATE])
        state['requests'] = list(dict.fromkeys(server_key(runtime_key(key))
                                               for key in state.get('requests', [])))
        value[STATE] = state
    return value


@contextmanager
def buffered_settings(repo,value):
    """One final settings write while this transaction holds the account lock."""
    pending={'value':obj(value),'dirty':False}
    repo._pending_deletion_settings=pending
    try:
        yield
        if pending['dirty']:
            repo.db.execute('UPDATE kini_private.accounts SET settings=?::jsonb,updated_at=CURRENT_TIMESTAMP WHERE id=?',
                            (json.dumps(storage_settings(pending['value']),ensure_ascii=False),repo.account_id))
    finally:
        del repo._pending_deletion_settings


def reads(repo,statements):
    batch=getattr(repo.db,'read_batch',None)
    return batch(statements) if callable(batch) else [repo.db.execute(q,a) for q,a in statements]


def lock_deletion_account(repo,account):
    current,_=reads(repo,[('SELECT id,settings,auth_version,active FROM kini_private.accounts WHERE id=? FOR UPDATE',(repo.account_id,)),
                         ('SELECT pg_advisory_xact_lock(hashtextextended(?,81202))',(repo.account_id,))])
    row=current.fetchone()
    if not row or not row['active'] or row['auth_version']!=account['auth_version']:
        raise DeletionError('account_deleted',401)
    return dict(row)


def assert_not_deleted(repo, request_key=None, cooking_id=None, *, account_settings=None):
    state=obj((settings(repo) if account_settings is None else account_settings).get(STATE))
    if ((request_key and runtime_key(request_key) in [runtime_key(key) for key in state.get('requests',[])]) or
            (cooking_id and str(cooking_id) in state.get('cooking',[]))):
        raise DeletionError('deleted_record_cannot_be_replayed',409)


def remember_replaced_request(repo, request_key, *, account_settings=None):
    """Keep obsolete save keys blocked after a later edit or deletion.

    Called inside the meal write transaction with the household row locked.
    Only the request key is retained, never the old meal contents.
    """
    value=settings(repo) if account_settings is None else account_settings
    state=obj(value.get(STATE))
    state['requests']=list(dict.fromkeys([*state.get('requests',[]),str(request_key)]))
    value[STATE]=state;save_settings(repo,value)


def exists(repo, table):
    assert table in TABLES
    if callable(getattr(repo.db,'read_batch',None)):
        present=getattr(repo,'_deletion_table_presence',None)
        if present is None:
            cursors=repo.db.read_batch([('SELECT to_regclass(?) IS NOT NULL AS found',('kini_private.'+t,)) for t in TABLES])
            present={t:cursor.fetchone()['found'] for t,cursor in zip(TABLES,cursors)}
            repo._deletion_table_presence=present
        return present[table]
    return repo.db.execute('SELECT to_regclass(?) IS NOT NULL AS found',
                           ('kini_private.'+table,)).fetchone()['found']


def require_privilege(repo, table, operation):
    # Relation/column names below are internal constants, never user input.
    for privilege in operation.split(','):
        allowed=repo.db.execute('SELECT has_table_privilege(current_user,?,?) AS allowed',
                                ('kini_private.'+table,privilege)).fetchone()['allowed']
        if not allowed: raise DeletionError('deletion_permission_required',503)


def require_capability(repo, kind):
    if kind=='account':
        require_privilege(repo,'accounts','DELETE')
        return
    checks=[]
    def table_rights(table):
        checks.extend(('SELECT has_table_privilege(current_user,?,?) AS allowed',
                       ('kini_private.'+table,privilege)) for privilege in ('SELECT','DELETE'))
    for table in ('meals','operation_logs'): table_rights(table)
    for table in ('external_meals','external_meal_members','ai_preference_analysis'):
        if exists(repo,table): table_rights(table)
    if kind=='member':
        for table in ('members','recommendations'):
            table_rights(table)
        for table in ('recommendations','cooking_sessions'):
            # Column grants are deliberately tested individually, not promoted.
            columns=(('participant_ids','conditions','candidates','selected_candidate_id','status','completed_at')
                     if table=='recommendations' else ('recommendation_id','ingredients','revision','status','completed_at','updated_at'))
            if table == 'cooking_sessions' and compact_storage(): columns=(*columns,'review')
            for col in columns:
                checks.append(('SELECT has_column_privilege(current_user,?,?,?) AS allowed',
                               ('kini_private.'+table,col,'UPDATE')))
        if exists(repo,'conversation_sessions'):
            table_rights('conversation_sessions')
    if not all(cursor.fetchone()['allowed'] for cursor in reads(repo,checks)):
        raise DeletionError('deletion_permission_required',503)


def target(repo,kind,identifier,member_id=None):
    identifier=entity_id(identifier)
    if kind=='account':
        if identifier!=repo.account_id: raise PermissionError()
        row=repo.db.execute('SELECT id,auth_version,updated_at FROM kini_private.accounts WHERE id=?',
                            (identifier,)).fetchone()
    elif kind=='member':
        row=repo.db.execute('SELECT * FROM kini_private.members WHERE account_id=? AND id=? FOR UPDATE',
                            (repo.account_id,identifier)).fetchone()
    elif kind=='meal':
        row=repo.db.execute('SELECT * FROM kini_private.meals WHERE account_id=? AND id=?',
                            (repo.account_id,identifier)).fetchone()
        if row:
            if member_id and entity_id(row['member_id'])!=entity_id(member_id): raise PermissionError()
        elif exists(repo,'external_meals'):
            if not member_id: raise ValueError('외식에서 삭제할 구성원을 선택해 주세요.')
            row=repo.db.execute('''SELECT e.*,em.member_id,em.intake FROM kini_private.external_meals e
                JOIN kini_private.external_meal_members em ON em.account_id=e.account_id AND em.meal_id=e.id
                WHERE e.account_id=? AND e.id::text=? AND em.member_id=?''',
                (repo.account_id,identifier,entity_id(member_id))).fetchone()
            if row: row={**dict(row),'external':True}
    else: raise ValueError('삭제 대상을 확인해 주세요.')
    if not row: raise DeletionError('deletion_target_not_found',404)
    return dict(row)


def target_fingerprint(repo,kind,row):
    if kind=='account':
        tables=[t for t in TABLES if exists(repo,t)]
        cursors=reads(repo,[("SELECT md5(COALESCE(string_agg(to_jsonb(t)::text, E'\\n' ORDER BY to_jsonb(t)::text),'')) AS value FROM kini_private."+t+' t WHERE account_id=?',
                            (repo.account_id,)) for t in tables])
        hashes=[[t,cursor.fetchone()['value']] for t,cursor in zip(tables,cursors)]
        return digest([row,hashes])
    if kind!='member': return digest(row)
    identifier=entity_id(row['id'])
    # New linked records after preview require the user to review the scope again.
    statements=[('SELECT * FROM kini_private.meals WHERE account_id=? AND member_id=? ORDER BY id',
                 (repo.account_id,identifier))]
    labels=['meals']
    if exists(repo,'external_meal_members'):
        statements.append(('SELECT * FROM kini_private.external_meal_members WHERE account_id=? AND member_id=? ORDER BY meal_id',
                           (repo.account_id,identifier)));labels.append('external')
    statements.extend([('SELECT * FROM kini_private.recommendations WHERE account_id=? AND participant_ids @> ?::jsonb ORDER BY id',
                        (repo.account_id,json.dumps([identifier]))),('''SELECT c.* FROM kini_private.cooking_sessions c
        JOIN kini_private.recommendations r ON r.account_id=c.account_id AND r.id=c.recommendation_id
        WHERE c.account_id=? AND r.participant_ids @> ?::jsonb ORDER BY c.id''',
        (repo.account_id,json.dumps([identifier])))])
    labels.extend(['recommendations','cooking'])
    snapshot={label:[dict(r) for r in cursor.fetchall()] for label,cursor in zip(labels,reads(repo,statements))}
    snapshot.setdefault('external',[])
    repo._deletion_member_snapshot=(identifier,snapshot)
    return digest([row,snapshot['meals'],snapshot['external'],snapshot['recommendations'],snapshot['cooking']])


def preview(repo,account,kind,identifier,member_id,signer):
    repo._deletion_table_presence=None
    row=target(repo,kind,identifier,member_id)
    require_capability(repo,kind)
    value={'account_id':repo.account_id,'auth_version':account['auth_version'],'kind':kind,
           'target_id':entity_id(identifier),'member_id':entity_id(row['member_id']) if kind=='meal' else None,
           'fingerprint':target_fingerprint(repo,kind,row)}
    counts={}
    if kind=='account':
        tables=[t for t in TABLES if exists(repo,t)]
        counts={t:cursor.fetchone()['n'] for t,cursor in zip(tables,reads(repo,[
            ('SELECT count(*) AS n FROM kini_private.'+t+' WHERE account_id=?',(repo.account_id,)) for t in tables]))}
    elif kind=='member':
        snapshot=repo._deletion_member_snapshot[1]
        counts['meals']=len(snapshot['meals'])
        if exists(repo,'external_meal_members'):
            counts['external_meals']=len(snapshot['external'])
        args=(repo.account_id,json.dumps([entity_id(identifier)]))
        counts['recommendations']=len(snapshot['recommendations'])
        counts['cooking_sessions']=len(snapshot['cooking'])
        if exists(repo,'conversation_sessions'):
            counts['conversation_sessions']=repo.db.execute('''SELECT count(*) AS n FROM kini_private.conversation_sessions c
                JOIN kini_private.recommendations r ON r.account_id=c.account_id AND r.id=c.source_recommendation_id
                WHERE c.account_id=? AND r.participant_ids @> ?::jsonb''',args).fetchone()['n']
    else: counts['personal_meals']=1
    return {'kind':kind,'target_id':value['target_id'],'member_id':value['member_id'],
            'counts':counts,'confirmation_token':signer.dumps(value),'expires_in':300,
            'inventory_automatically_restored':False,
            'notice':('가구 계정과 연결된 프로필·재고·식사·대화·알림을 삭제합니다. 백업과 외부 제공업체의 사본 삭제는 별도 운영 정책을 따릅니다.'
                      if kind=='account' else
                      '프로필과 연결된 개인 식사·영양·대화·알림을 삭제합니다. 관련 공동 추천은 무효화하고 진행 중인 조리는 종료합니다. 다른 가족의 식사 기록과 공동 재고는 유지합니다. 파생 분석은 남은 기록으로 다시 계산합니다.'
                      if kind=='member' else
                      '선택한 개인 식사와 연결된 영양·관련 알림을 삭제합니다. 다른 가족의 식사와 현재 재고는 유지합니다.')}


def cooking_ids(row):
    return {uid(i['cooking_session_id']) for i in obj(row.get('items'),list) if i.get('cooking_session_id')}


def linked_meals(repo,cooking_id):
    return repo.db.execute('''SELECT id FROM kini_private.meals m WHERE account_id=? AND EXISTS
        (SELECT 1 FROM jsonb_array_elements(m.items) i WHERE i->>'cooking_session_id'=?)''',
        (repo.account_id,cooking_id)).fetchall()


def clear_derived(repo):
    if exists(repo,'ai_preference_analysis'):
        erase(repo,'ai_preference_analysis','account_id=?',(repo.account_id,))


def erase(repo,table,where,args):
    """RLS must not silently turn a requested deletion into partial success."""
    assert table in TABLES
    if getattr(repo.db,'is_postgres',False):
        # Both scans use the same command snapshot and the same scoped role.
        # Keep the expected/deleted comparison; combine only the round trip.
        row=repo.db.execute('WITH expected AS MATERIALIZED (SELECT count(*) AS n FROM kini_private.'+table+' WHERE '+where+'), '
            'removed AS (DELETE FROM kini_private.'+table+' WHERE '+where+' RETURNING 1) '
            'SELECT (SELECT n FROM expected) AS expected,(SELECT count(*) FROM removed) AS removed',
            (*args,*args)).fetchone()
        if row['removed']!=row['expected']: raise DeletionError('deletion_permission_required',503)
        return
    count=repo.db.execute('SELECT count(*) AS n FROM kini_private.'+table+' WHERE '+where,args).fetchone()['n']
    result=repo.db.execute('DELETE FROM kini_private.'+table+' WHERE '+where,args)
    if result.rowcount!=count: raise DeletionError('deletion_permission_required',503)


def remove_personal_meal(repo,row,*,offer):
    if row.get('external'):
        result=repo.db.execute('DELETE FROM kini_private.external_meal_members WHERE account_id=? AND meal_id=? AND member_id=?',
                               (repo.account_id,row['id'],row['member_id']))
        if result.rowcount!=1: raise DeletionError('deletion_permission_required',503)
        value=settings(repo);state=obj(value.get(STATE))
        state['requests']=list(dict.fromkeys([*state.get('requests',[]),private_id(row['id'])]))
        value[STATE]=state;save_settings(repo,value)
        remaining=repo.db.execute('SELECT 1 FROM kini_private.external_meal_members WHERE account_id=? AND meal_id=?',
                                  (repo.account_id,row['id'])).fetchone()
        if not remaining: erase(repo,'external_meals','account_id=? AND id=?',(repo.account_id,row['id']))
        return
    external_requests=[]
    if compact_storage() and exists(repo,'external_meal_members'):
        links=repo.db.execute("SELECT meal_id FROM kini_private.external_meal_members WHERE account_id=? AND member_id=? AND intake->>'meal_record_id'=?",
                              (repo.account_id,row['member_id'],row['id'])).fetchall()
        for link in links:
            audits=repo.db.execute("SELECT correlation_id FROM kini_private.operation_logs WHERE account_id=? AND event_name='external_meal_saved' AND details->>'record_id'=?",
                                   (repo.account_id,link['meal_id'])).fetchall()
            external_requests.extend(str(a['correlation_id']) for a in audits)
            erase(repo,'external_meal_members',"account_id=? AND meal_id=? AND member_id=?",
                  (repo.account_id,link['meal_id'],row['member_id']))
            remaining=repo.db.execute('SELECT 1 FROM kini_private.external_meal_members WHERE account_id=? AND meal_id=?',
                                      (repo.account_id,link['meal_id'])).fetchone()
            if not remaining:
                erase(repo,'external_meals','account_id=? AND id=?',(repo.account_id,link['meal_id']))
                erase(repo,'operation_logs',"account_id=? AND event_name='external_meal_saved' AND details->>'record_id'=?",
                      (repo.account_id,link['meal_id']))
    result=repo.db.execute('DELETE FROM kini_private.meals WHERE account_id=? AND id=?',
                           (repo.account_id,row['id']))
    if result.rowcount!=1: raise DeletionError('deletion_permission_required',503)
    # Do not regenerate a deleted meal via a lost/replayed save or old cooking.
    value=settings(repo);state=obj(value.get(STATE))
    audits=repo.db.execute("SELECT details FROM kini_private.operation_logs WHERE account_id=? AND category='nutrition_recalc' AND details->>'record_id'=?",
                           (repo.account_id,entity_id(row['id']))).fetchall()
    earlier=[str(v) for a in audits if (v:=obj(a['details']).get('previous_request_key'))]
    state['requests']=list(dict.fromkeys([*state.get('requests',[]),str(row['save_request_key']),*earlier,*external_requests]))
    state['slots']=list(dict.fromkeys([*state.get('slots',[]),digest([entity_id(row['member_id']),str(row['meal_date']),row['meal_slot']])]))
    ids=cooking_ids(row);state['cooking']=list(dict.fromkeys([*state.get('cooking',[]),*sorted(ids)]))
    if offer:
        offers=obj(state.get('restore_offers'))
        for cid in ids:
            if linked_meals(repo,cid): continue
            events=repo.db.execute("SELECT id,items FROM kini_private.inventory_events WHERE account_id=? AND cooking_session_id=? AND event_type IN ('cooking','stock_out') AND status='applied'",
                                   (repo.account_id,cid)).fetchall()
            if events: offers.setdefault(cid,{'status':'pending'})
        state['restore_offers']=offers
    value[STATE]=state;save_settings(repo,value)
    # Remove old enrichment snapshots; never leave a recoverable copy of the meal.
    erase(repo,'operation_logs','''account_id=? AND
        ((category='nutrition_recalc' AND details->>'record_id'=?) OR
         (category='reminder' AND member_id=? AND details->>'meal_date'=? AND details->>'meal_slot'=?))''',
        (repo.account_id,entity_id(row['id']),row['member_id'],str(row['meal_date']),row['meal_slot']))


def scrub_member(value,identifier):
    """Remove explicitly member-keyed payloads; shared ingredient quantities stay intact."""
    if isinstance(value,list):
        return [scrub_member(v,identifier) for v in value if v!=identifier and not
                (isinstance(v,dict) and any(str(v.get(k,''))==identifier for k in ('member_id','respondent_member_id')))]
    if isinstance(value,dict):
        return {k:scrub_member(v,identifier) for k,v in value.items() if k!=identifier}
    return value


def remove_member_meals(repo,rows):
    if not rows: return
    if not getattr(repo.db,'is_postgres',False):
        for row in rows: remove_personal_meal(repo,dict(row),offer=False)
        return
    ids=[entity_id(row['id']) for row in rows]
    removed=repo.db.execute('DELETE FROM kini_private.meals WHERE account_id=? AND id::text=ANY(?::text[]) RETURNING id',
                            (repo.account_id,ids))
    if removed.rowcount!=len(ids): raise DeletionError('deletion_permission_required',503)
    audits=repo.db.execute("SELECT details FROM kini_private.operation_logs WHERE account_id=? AND category='nutrition_recalc' AND details->>'record_id'=ANY(?::text[])",
                           (repo.account_id,ids)).fetchall()
    earlier=[str(v) for a in audits if (v:=obj(a['details']).get('previous_request_key'))]
    value=settings(repo);state=obj(value.get(STATE))
    state['requests']=list(dict.fromkeys([*state.get('requests',[]),*[str(r['save_request_key']) for r in rows],*earlier]))
    state['slots']=list(dict.fromkeys([*state.get('slots',[]),*[digest([entity_id(r['member_id']),str(r['meal_date']),r['meal_slot']]) for r in rows]]))
    state['cooking']=list(dict.fromkeys([*state.get('cooking',[]),*sorted(set().union(*(cooking_ids(r) for r in rows)))]))
    value[STATE]=state;save_settings(repo,value)
    # Member-wide reminder cleanup follows below; enrichment may have no member_id.
    erase(repo,'operation_logs',"account_id=? AND category='nutrition_recalc' AND details->>'record_id'=ANY(?::text[])",
          (repo.account_id,ids))


def remove_member_external(repo,identifier,rows):
    if not rows: return
    if not getattr(repo.db,'is_postgres',False):
        for row in rows: remove_personal_meal(repo,{'id':row['meal_id'],'member_id':identifier,'external':True},offer=False)
        return
    ids=[private_id(row['meal_id']) for row in rows]
    removed=repo.db.execute('DELETE FROM kini_private.external_meal_members WHERE account_id=? AND member_id=? AND meal_id::text=ANY(?::text[])',
                            (repo.account_id,identifier,ids))
    if removed.rowcount!=len(ids): raise DeletionError('deletion_permission_required',503)
    value=settings(repo);state=obj(value.get(STATE))
    state['requests']=list(dict.fromkeys([*state.get('requests',[]),*ids]))
    value[STATE]=state;save_settings(repo,value)
    erase(repo,'external_meals','''account_id=? AND id::text=ANY(?::text[]) AND NOT EXISTS
        (SELECT 1 FROM kini_private.external_meal_members em WHERE em.account_id=kini_private.external_meals.account_id
         AND em.meal_id=kini_private.external_meals.id)''',(repo.account_id,ids))


def remove_member(repo,identifier):
    identifier=entity_id(identifier)
    saved=getattr(repo,'_deletion_member_snapshot',None)
    snapshot=saved[1] if saved and saved[0]==identifier else None
    meals=snapshot['meals'] if snapshot is not None else repo.db.execute(
        'SELECT * FROM kini_private.meals WHERE account_id=? AND member_id=?',(repo.account_id,identifier)).fetchall()
    remove_member_meals(repo,meals)
    if exists(repo,'external_meal_members'):
        outside=snapshot['external'] if snapshot is not None else repo.db.execute(
            'SELECT meal_id FROM kini_private.external_meal_members WHERE account_id=? AND member_id=?',(repo.account_id,identifier)).fetchall()
        remove_member_external(repo,identifier,outside)
    # Delete linked raw conversations before removing their recommendation context.
    recs=snapshot['recommendations'] if snapshot is not None else repo.db.execute('''SELECT id,participant_ids,conditions FROM kini_private.recommendations
        WHERE account_id=? AND participant_ids @> ?::jsonb''',(repo.account_id,json.dumps([identifier]))).fetchall()
    for rec in recs:
        if exists(repo,'conversation_sessions'):
            erase(repo,'conversation_sessions','account_id=? AND source_recommendation_id=?',(repo.account_id,rec['id']))
        drafts=([d for d in snapshot['cooking'] if str(d['recommendation_id'])==str(rec['id'])] if snapshot is not None else
                repo.db.execute('SELECT id,ingredients,status'+(',review' if compact_storage() else '')+' FROM kini_private.cooking_sessions WHERE account_id=? AND recommendation_id=?',
                                (repo.account_id,rec['id'])).fetchall())
        for draft in drafts:
            # Detach from an invalidated recommendation; keep shared journal references.
            lines=scrub_member(decode_row(draft)['ingredients'],identifier)
            if compact_storage():
                # Keep shared unknown material lines while dropping invalidated private plans/reviews.
                unknown=[entry for line in lines for entry in obj(line.get(UNMEASURED),list)]
                lines.extend(unknown)
            for line in lines:
                for key in list(line):
                    if key.startswith('_'): line.pop(key)
            updated=update_ingredients(repo,draft['id'],lines,detached=True)
            if updated.rowcount!=1: raise DeletionError('deletion_permission_required',503)
        remaining=[str(p) for p in obj(rec['participant_ids'],list) if str(p)!=identifier]
        if remaining:
            old=obj(rec['conditions'])
            if compact_storage():
                from .recommendation_storage import conditions_for_storage
                conditions=conditions_for_storage(old)
            else:
                conditions={k:v for k,v in old.items() if k in {
                    'household_id','meal_type','cook_time_limit_minutes','purchase_allowed',
                    'required_ingredients','featured_ingredients','excluded_ingredients','nutrition_focus'}}
                conditions['participant_ids']=remaining
            # Per-family ranking results and explanations are no longer valid.
            updated=repo.db.execute('''UPDATE kini_private.recommendations SET participant_ids=?::jsonb,conditions=?::jsonb,
                candidates='[]'::jsonb,selected_candidate_id=NULL,status='failed',completed_at=CURRENT_TIMESTAMP
                WHERE account_id=? AND id=?''',(json.dumps(remaining),json.dumps(conditions),repo.account_id,rec['id']))
            if updated.rowcount!=1: raise DeletionError('deletion_permission_required',503)
        else:
            erase(repo,'recommendations','account_id=? AND id=?',(repo.account_id,rec['id']))
    erase(repo,'operation_logs','account_id=? AND (member_id=? OR strpos(details::text,to_jsonb(?::text)::text)>0)',
          (repo.account_id,identifier,identifier))
    repo.db.execute("UPDATE kini_private.meals SET feedback='{}'::jsonb WHERE account_id=? AND (feedback->>'member_id'=? OR feedback->>'respondent_member_id'=?)",
                    (repo.account_id,identifier,identifier))
    result=repo.db.execute('DELETE FROM kini_private.members WHERE account_id=? AND id=?',(repo.account_id,identifier))
    if result.rowcount!=1: raise DeletionError('deletion_permission_required',503)


def confirm(repo,account,data,signer):
    if set(data)-{'confirmation_token','confirmed','password'} or data.get('confirmed') is not True:
        raise ValueError('삭제 범위를 확인해 주세요.')
    try: proof=signer.loads(data['confirmation_token'],max_age=300)
    except (BadSignature,SignatureExpired,TypeError): raise DeletionError('deletion_confirmation_expired') from None
    if proof.get('account_id')!=repo.account_id or proof.get('auth_version')!=account['auth_version']:
        raise PermissionError()
    repo._deletion_table_presence=None
    repo._deletion_member_snapshot=None
    with repo.db:
        current=lock_deletion_account(repo,account)
        with buffered_settings(repo,current['settings']):
            receipt=digest(proof)
            state=obj(settings(repo).get(STATE))
            if receipt in state.get('receipts',[]):
                return {'deleted':True,'kind':proof['kind'],'target_id':proof['target_id'],
                        'inventory_automatically_restored':False,'replayed':True}
            row=target(repo,proof['kind'],proof['target_id'],proof.get('member_id'))
            require_capability(repo,proof['kind'])
            if target_fingerprint(repo,proof['kind'],row)!=proof['fingerprint']: raise DeletionError('deletion_target_changed')
            if proof['kind']=='account':
                from werkzeug.security import check_password_hash
                password=data.get('password')
                if not isinstance(password,str) or not 0<len(password)<=4096: raise ValueError('현재 비밀번호를 입력해 주세요.')
                saved=repo.db.execute('SELECT password_hash FROM kini_private.accounts WHERE id=?',(repo.account_id,)).fetchone()
                if not saved or not check_password_hash(saved['password_hash'],password):
                    raise DeletionError('deletion_password_invalid',403)
                result=repo.db.execute('DELETE FROM kini_private.accounts WHERE id=?',(repo.account_id,))
                if result.rowcount!=1: raise DeletionError('deletion_permission_required',503)
            else:
                if proof['kind']=='member': remove_member(repo,proof['target_id'])
                else: remove_personal_meal(repo,row,offer=True)
                clear_derived(repo)
                value=settings(repo);state=obj(value.get(STATE))
                state['receipts']=list(dict.fromkeys([*state.get('receipts',[]),receipt]))
                value[STATE]=state;save_settings(repo,value)
    return {'deleted':True,'kind':proof['kind'],'target_id':proof['target_id'],
            'inventory_automatically_restored':False}


def restoration_offers(repo):
    state=obj(settings(repo).get(STATE));offers=[]
    for cid,offer in obj(state.get('restore_offers')).items():
        if offer.get('status')!='pending' or linked_meals(repo,cid): continue
        lines=[]
        events=repo.db.execute("SELECT id,items FROM kini_private.inventory_events WHERE account_id=? AND cooking_session_id=? AND event_type IN ('cooking','stock_out') AND status='applied'",
                               (repo.account_id,cid)).fetchall()
        for event in events:
            for line in obj(event['items'],list):
                used=Decimal(str(line['delta']))
                if used>=0: continue
                restored=repo.db.execute('''SELECT id FROM kini_private.inventory_events e WHERE account_id=? AND event_type='restore'
                    AND status='applied' AND EXISTS(SELECT 1 FROM jsonb_array_elements(e.items) x
                        WHERE x->>'original_event_id'=? AND x->>'original_item_id'=?)''',
                    (repo.account_id,inventory_event_id(event['id']),line['id'])).fetchone()
                if not restored:
                    lines.append({'event_id':inventory_event_id(event['id']),'item_id':runtime_key(line['id']),
                        'inventory_item_id':line['inventory_item_id'],'name':line.get('name','차감 재료'),
                        'unit':line['unit'],'quantity':float(-used)})
        offers.append({'cooking_session_id':cid,'items':lines})
    return offers


def respond_restoration(repo,cooking_id,data):
    from .lg_kini_cooking import canonical_cooking_reference
    cid=canonical_cooking_reference(repo,cooking_id)
    if set(data)-{'action','items','confirmed'} or data.get('action') not in {'restore','dismiss'}:
        raise ValueError()
    if data.get('confirmed') is not True: raise ValueError('선택한 복구 내용을 확인해 주세요.')
    with repo.db:
        lock_account(repo)
        value=settings(repo);state=obj(value.get(STATE));offers=obj(state.get('restore_offers'))
        if cid not in offers or offers[cid].get('status')!='pending': raise DeletionError('restore_offer_unavailable')
        offer=next((o for o in restoration_offers(repo) if o['cooking_session_id']==cid),None)
        if offer is None: raise DeletionError('restore_offer_unavailable')
        if data['action']=='restore':
            choices=data.get('items')
            if not isinstance(choices,list) or not choices or len(choices)>100: raise ValueError()
            keys=[]
            for choice in choices:
                if not isinstance(choice,dict) or set(choice)!={'event_id','item_id'}: raise ValueError()
                keys.append((inventory_event_id(choice['event_id']),uid(choice['item_id'])))
            if len(set(keys))!=len(keys): raise ValueError()
            by_key={(line['event_id'],line['item_id']):line for line in offer['items']}
            if not set(keys)<=by_key.keys(): raise DeletionError('restore_offer_changed')
            changes=[]
            for key in keys:
                line=by_key[key]
                stock=repo.db.execute('SELECT quantity,unit FROM kini_private.inventory_items WHERE account_id=? AND id=? FOR UPDATE',
                                      (repo.account_id,line['inventory_item_id'])).fetchone()
                if not stock or stock['unit']!=line['unit']: raise DeletionError('restore_stock_changed')
                before=Decimal(str(stock['quantity']));delta=Decimal(str(line['quantity']))
                changes.append({'id':str(uuid4()),'inventory_item_id':line['inventory_item_id'],'unit':line['unit'],
                    'before':float(before),'after':float(before+delta),'delta':float(delta),
                    'original_event_id':key[0],'original_item_id':key[1]})
            cooking_type='text' if canonical_private_storage() else 'uuid'
            repo.db.execute("SELECT kini_private.apply_inventory_event(?,?::uuid,?,'restore','manual',?::"+cooking_type+",?::jsonb)",
                            (repo.account_id,str(uuid4()),digest(changes),cid,json.dumps(changes)))
        elif data.get('items'): raise ValueError()
        offers[cid]={'status':'restored' if data['action']=='restore' else 'dismissed'}
        state['restore_offers']=offers;value[STATE]=state;save_settings(repo,value)
    return {'status':offers[cid]['status']}
