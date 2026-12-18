"""Apply the reviewed accounts design only to a derived local SQLite snapshot.

This file has no Supabase/SSH/network access. The collected source stays intact.
The SQLite snapshot stores logical PostgreSQL definitions and rows, not a running
PostgreSQL cluster. Authentication, scheduling and production migrations are out
of scope; no consent is fabricated.
"""
import argparse
import copy
import datetime
import hashlib
import json
import shutil
import sqlite3
from pathlib import Path

OUT=Path(__file__).resolve().parents[2]/'output/db-explorer'
SOURCE=OUT/'snapshot.sqlite3'
TARGET=OUT/'snapshot.accounts-local.sqlite3'
DEFAULT_SETTINGS={'household_meals':json.loads((Path(__file__).resolve().parents[2]/'app/config/codebooks/accounts.json').read_text(encoding='utf-8'))['fields']['settings.household_meals']['default']}
GOALS=['nutrition_balance','weight_energy_management','sodium_management','protein_management','vegetable_intake']

def sha(path):
    digest=hashlib.sha256()
    with path.open('rb') as f:
        for part in iter(lambda:f.read(1024*1024),b''):digest.update(part)
    return digest.hexdigest()

def encode(v):return json.dumps(v,ensure_ascii=False,separators=(',',':'),allow_nan=False)

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--rebuild',action='store_true',help='Explicitly replace an existing derived local snapshot from the unchanged source.')
    args=parser.parse_args()
    if TARGET.exists() and not args.rebuild:parser.error('Local revision already exists. Use --rebuild only to explicitly discard and regenerate that local copy.')
    source_hash=sha(SOURCE)
    pending=OUT/'snapshot.accounts-local.new.sqlite3'
    if pending.exists():pending.unlink()
    shutil.copyfile(SOURCE,pending)
    now=datetime.datetime.now(datetime.timezone.utc).isoformat()
    db=sqlite3.connect(pending)
    db.row_factory=sqlite3.Row
    meta={r['key']:json.loads(r['value']) for r in db.execute('SELECT key,value FROM snapshot')}
    assert meta['project_ref']=='rgmtyjsmojsfqzdzawvu'
    relations=list(db.execute('SELECT * FROM relations ORDER BY id'))
    account_relation=next(r for r in relations if r['schema_name']=='kini_private' and r['table_name']=='accounts')
    member_relation=next(r for r in relations if r['schema_name']=='kini_private' and r['table_name']=='members')
    accounts=[(r['ordinal'],json.loads(r['body'])) for r in db.execute('SELECT ordinal,body FROM records WHERE relation_id=?',(account_relation['id'],))]
    assert accounts
    id_map={a['id']:'H'+str(i).zfill(6) for i,(_,a) in enumerate(sorted(accounts,key=lambda pair:pair[1]['login_name']),1)}
    account_by_old={a['id']:a for _,a in accounts}
    # Do not turn a historical household consent into each member's consent.
    assert all(a['consents']==[] for _,a in accounts),'nonempty_household_consents_require_explicit_review'
    assert all(not a['settings'].get('inventory_storage_classes') for _,a in accounts),'inventory_overrides_need_explicit_mapping'
    member_rows=[json.loads(r['body']) for r in db.execute('SELECT body FROM records WHERE relation_id=?',(member_relation['id'],))]
    assert all(r.get('reminder_settings',{})=={} for r in member_rows),'nonempty_personal_reminders_require_merge_policy'
    changes=[]
    def remap(v):
        if isinstance(v,str):return id_map.get(v,v)
        if isinstance(v,list):return [remap(x) for x in v]
        if isinstance(v,dict):return {id_map.get(k,k):remap(x) for k,x in v.items()}
        return v
    for relation in relations:
        schema=json.loads(relation['metadata']);schema_changed=False;changed_rows=0
        if relation['id']==account_relation['id']:
            schema['columns']=[c for c in schema['columns'] if c['name']!='consents']
            schema['constraints']=[c for c in schema['constraints'] if 'consents' not in c['name']]
            for index,col in enumerate(schema['columns'],1):
                col['position']=index
                if col['name']=='id':col.update(type='text',default_sql=None,comment='가구 고유 코드. H000001 형식은 로컬 검토용이며 최종 생성 규칙은 확인 필요.')
                elif col['name']=='settings':col.update(default_sql="'"+encode(DEFAULT_SETTINGS).replace("'","''")+"'::jsonb",comment='가족이 직접 지정하는 공통 선호·식생활 목표·식사 알림. 로컬 검토용 기본 구조.')
                elif col['name']=='auth_version':col['comment']='계정 인증 버전. 유지. 일반 로그아웃은 기기별 세션, 전체 로그아웃에서 증가하는 방향. 앱 동작 구현은 별도.'
            schema['comment']='가구 로그인 계정. 로컬 변경본: 짧은 가구 코드·공통 설정. 개인 동의는 members.consents에 저장.'
            schema_changed=True
        if relation['id']==member_relation['id']:
            assert not any(c['name']=='consents' for c in schema['columns'])
            schema['columns'].append({'name':'consents','position':max(c['position'] for c in schema['columns'])+1,'type':'jsonb','not_null':True,'default_sql':"'[]'::jsonb",'comment':'개인별 동의 이력 배열. purpose/version/decision/decided_at/actor. 실제 의사 확인 전 항목을 만들지 않음.'})
            schema['constraints'].append({'name':'members_consents_array_local','type':'c','definition':"CHECK (jsonb_typeof(consents) = 'array') /* 로컬 논리 정의; Supabase 미적용 */"})
            for col in schema['columns']:
                if col['name']=='reminder_settings':col['comment']='기존 개인 알림 필드. 현재 전부 빈 객체이며 공통 시각은 accounts.settings.meal_reminders에서 관리. 컬럼 제거 여부는 members 점검에서 결정.'
            schema_changed=True
        for col in schema['columns']:
            if relation['schema_name']=='kini_private' and col['name']=='account_id':
                col.update(type='text',comment='로컬 accounts.id의 짧은 가구 코드 참조. 원본 UUID는 원본 스냅샷·ID 대응표에 보존.');schema_changed=True
        if schema_changed:db.execute('UPDATE relations SET metadata=? WHERE id=?',(encode(schema),relation['id']))
        for record in list(db.execute('SELECT ordinal,body FROM records WHERE relation_id=?',(relation['id'],))):
            original=json.loads(record['body']);updated=remap(original)
            if relation['id']==account_relation['id']:
                settings=copy.deepcopy(original['settings'])
                settings.pop('legacy_household_id',None);settings.pop('inventory_storage_classes',None)
                for key,value in DEFAULT_SETTINGS.items():
                    assert key not in settings,'existing_common_setting_requires_review'
                    settings[key]=copy.deepcopy(value)
                updated['settings']=settings;updated.pop('consents');updated['updated_at']=now
            if relation['id']==member_relation['id']:
                updated['consents']=[]
                updated['updated_at']=now
            if updated!=original:
                db.execute('UPDATE records SET body=? WHERE relation_id=? AND ordinal=?',(encode(updated),relation['id'],record['ordinal']));changed_rows+=1
        if schema_changed or changed_rows:changes.append({'schema':relation['schema_name'],'table':relation['table_name'],'schema_changed':schema_changed,'changed_rows':changed_rows})
    summary=meta['summary'];summary['columns']=sum(len(json.loads(r[0])['columns']) for r in db.execute('SELECT metadata FROM relations'))
    notes=meta['notes']+[
        '현재 표시값은 원본이 아닌 로컬 accounts 변경본입니다. Supabase 수집 원본은 별도로 보존했습니다.',
        '가구 ID H000001/H000002 및 공통 설정 구조는 로컬 검토값입니다. Supabase·운영 앱에는 반영하지 않았습니다.',
        '공통 선호 배열은 빈 목록, 건강 목표는 미선택 null, 개인 동의는 빈 배열로 시작합니다.',
        '알림 enabled=true는 로컬 검토용 제안입니다. 실제 알림·추천·기기별 로그아웃 동작은 실행하지 않습니다.',
        '현재 두 가구의 기존 재고 분류 지정과 8명 개인 알림 설정은 비어 있어 제거/기본값 반영 시 잃은 설정이 없습니다.',
        '가구 ID의 정확히 일치하는 구조화 값·키만 치환했습니다. 과거 원문 텍스트·해시·요청 키는 역사 자료로 보존했습니다.',
    ]
    review={'kind':'local_accounts_revision','modified_at':now,'source_sha256':source_hash,
        'settings_defaults':DEFAULT_SETTINGS,'health_goal_options':GOALS,
        'consent_fields':['purpose','version','decision','decided_at','actor'],
        'not_implemented':['운영 API·로그인 토큰의 UUID 계약 변경','기기별 세션·로그아웃 동작','알림 스케줄러·추천의 공통 설정 적용','재고 분류의 최종 저장 구조'],
        'pending_decisions':['짧은 가구 코드 생성 규칙','공통 알림 기본 활성 여부','개인 알림 필드 최종 제거','공통 선호·건강 목표 키/선택지 확정','동의 목적·대리인 표현·공유 범위'],
        'changes':changes}
    for key,value in [('summary',summary),('notes',notes),('local_revision',review)]:
        db.execute('INSERT OR REPLACE INTO snapshot VALUES (?,?)',(key,encode(value)))
    # Explicit account_id columns must all resolve to a current local account.
    for relation in relations:
        if relation['schema_name']!='kini_private':continue
        for (body,) in db.execute('SELECT body FROM records WHERE relation_id=?',(relation['id'],)):
            row=json.loads(body)
            if row.get('account_id') is not None:assert row['account_id'] in id_map.values(),relation['table_name']
    assert db.execute('SELECT count(*) FROM records').fetchone()[0]==summary['rows']
    db.commit();assert db.execute('PRAGMA integrity_check').fetchone()[0]=='ok';db.close()
    assert sha(SOURCE)==source_hash,'source_snapshot_changed'
    pending.replace(TARGET)
    report={**review,'id_mapping':[{'login_name':account_by_old[old]['login_name'],'old':old,'new':new} for old,new in id_map.items()]}
    (OUT/'accounts-local-changes.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({'local_copy':str(TARGET),'accounts':len(accounts),'members':len(member_rows),'changed_relations':len(changes),'source_unchanged':True},ensure_ascii=False))

if __name__=='__main__':main()
