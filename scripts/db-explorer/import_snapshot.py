"""Build a local SQLite snapshot from read-only browser exports and catalog stream."""
import argparse
import base64
import csv
import gzip
import hashlib
import json
import re
import sqlite3
from pathlib import Path

ROOT=Path(__file__).resolve().parents[2]
OUT=ROOT/'output/db-explorer'
SECRET=re.compile(r'^(password(_hash)?|encrypted_password|.*secret.*|api[_-]?key|access[_-]?token|refresh[_-]?token|authorization|bearer)$',re.I)
MARKER='[보호값 생략]'

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--aux-csv',type=Path,required=True)
    parser.add_argument('--counts-csv',type=Path,required=True)
    parser.add_argument('--supplement-csv',type=Path,required=True)
    args=parser.parse_args()
    meta=json.loads((OUT/'metadata.json').read_text(encoding='utf-8'))
    assert meta['project_ref']=='rgmtyjsmojsfqzdzawvu' and meta['read_only']=='on'
    csv.field_size_limit(1_000_000_000)
    blobs=OUT/'binary';blobs.mkdir(exist_ok=True)
    pending=OUT/'snapshot.new.sqlite3'
    if pending.exists():pending.unlink()
    db=sqlite3.connect(pending)
    db.executescript('''CREATE TABLE snapshot (key TEXT PRIMARY KEY,value TEXT NOT NULL);
        CREATE TABLE relations (id INTEGER PRIMARY KEY,schema_name TEXT NOT NULL,table_name TEXT NOT NULL,
        metadata TEXT NOT NULL,row_count INTEGER,status TEXT NOT NULL,masked INTEGER NOT NULL DEFAULT 0,
        UNIQUE(schema_name,table_name));
        CREATE TABLE records (relation_id INTEGER NOT NULL,ordinal INTEGER NOT NULL,body TEXT NOT NULL,
        PRIMARY KEY(relation_id,ordinal)) WITHOUT ROWID;''')
    keys={}
    for idx,table in enumerate(meta['tables'],1):
        keys[(table['schema'],table['name'])]=idx
        db.execute('INSERT INTO relations VALUES (?,?,?,?,NULL,?,0)',(idx,table['schema'],table['name'],json.dumps(table,ensure_ascii=False),'미수집'))
    for key in ['project','project_ref','checked_at','schemas']:
        db.execute('INSERT INTO snapshot VALUES (?,?)',(key,json.dumps(meta[key],ensure_ascii=False)))
    db.execute('INSERT INTO snapshot VALUES (?,?)',('notes',json.dumps([
        'LG_KINI의 PostgreSQL 내부 카탈로그(pg_*, information_schema)를 제외한 모든 12개 스키마를 포함합니다.',
        '원격 DB는 읽기 전용으로 조회했습니다. 이 화면은 로컬 스냅샷만 읽으며 편집 기능이 없습니다.',
        '비밀번호 해시·인증 토큰·비밀값은 보호값 생략으로 표시합니다. SQL 텍스트·예약 명령의 값도 생략합니다.',
        '이미지 bytea는 원본 바이트를 로컬 binary 폴더에 보관하고 선택한 행에서만 표시합니다. Storage 외부 파일 본문은 DB 행이 아닙니다.',
        '여러 읽기 전용 조회로 수집했습니다. 수집 중 원격 변경이 있으면 테이블 간 시점 차이가 있을 수 있습니다.',
        '실행 가능한 PostgreSQL 복제본이 아닌, 전체 구조·행 데이터의 조회용 SQLite 스냅샷입니다.'
    ],ensure_ascii=False)))
    def clean(v):
        if isinstance(v,dict):
            if '$binary' in v:
                body=base64.b64decode(v['$binary'],validate=True)
                digest=hashlib.sha256(body).hexdigest()
                target=blobs/digest
                if not target.exists():target.write_bytes(body)
                return {'$local_binary':digest,'bytes':len(body),'mime':'image/webp' if body[:4]==b'RIFF' and body[8:12]==b'WEBP' else 'application/octet-stream'}
            return {k:(MARKER if SECRET.fullmatch(k) else clean(value)) for k,value in v.items()}
        if isinstance(v,list):return [clean(x) for x in v]
        return v
    seen=set()
    def add_rows(schema,table,rows,expected=None):
        key=(schema,table);assert key in keys and key not in seen,key
        rid=keys[key];count=0;masked=False
        for count,row in enumerate(rows,1):
            assert isinstance(row,dict)
            row=clean(row);body=json.dumps(row,ensure_ascii=False,separators=(',',':'),allow_nan=False)
            masked|=MARKER in body
            db.execute('INSERT INTO records VALUES (?,?,?)',(rid,count,body))
        if expected is not None:assert count==expected,(key,count,expected)
        db.execute('UPDATE relations SET row_count=?,status=?,masked=? WHERE id=?',(count,'완료',int(masked),rid));seen.add(key)
    with args.aux_csv.open(encoding='utf-8-sig',newline='') as f:
        for record in csv.DictReader(f):
            assert record['read_only']=='on'
            add_rows(record['schema'],record['table_name'],json.loads(record['rows']))
    with args.counts_csv.open(encoding='utf-8-sig',newline='') as f:
        counts={(r['schema'],r['table_name']):int(r['total']) for r in csv.DictReader(f)}
    with args.supplement_csv.open(encoding='utf-8-sig',newline='') as f:
        supplements={}
        for r in csv.DictReader(f):
            assert r['read_only']=='on'
            supplements[(r['schema'],r['table_name'])]=(r['mode'],json.loads(r['rows']))
    context=None;complete=False;active=None;buffer=[]
    with gzip.open(OUT/'catalog.ndjson.gz','rt',encoding='utf-8') as f:
        for line in f:
            obj=json.loads(line)
            if obj['kind']=='context':
                assert obj['project_ref']==meta['project_ref'] and obj['read_only']
                context=obj;db.execute('INSERT INTO snapshot VALUES (?,?)',('catalog_checked_at',json.dumps(obj['checked_at'])))
            elif obj['kind']=='table':
                assert active is None
                active=obj;buffer=[]
            elif obj['kind']=='row':
                assert (obj['schema'],obj['table'])==(active['schema'],active['table'])
                buffer.append(obj['data'])
            elif obj['kind']=='end_table':
                key=(obj['schema'],obj['table'])
                assert len(buffer)==active['count']==obj['count']
                if key in supplements:
                    mode,extra=supplements.pop(key)
                    buffer=extra if mode=='replace' else buffer+extra
                assert len(buffer)==counts[key],(key,len(buffer),counts[key])
                add_rows(*key,buffer,counts[key]);active=None;buffer=[]
            elif obj['kind']=='complete':complete=obj['read_only'] and obj['tables']==len(counts)
    assert context and complete and active is None and not supplements
    assert len(seen)==len(keys),(len(seen),len(keys),'incomplete_snapshot')
    db.commit()
    total=db.execute('SELECT sum(row_count) FROM relations').fetchone()[0]
    result={'schemas':len(meta['schemas']),'relations':len(keys),'columns':sum(len(t['columns'] or []) for t in meta['tables']),'rows':total,
        'complete_relations':len(seen),'binary_files':len(list(blobs.iterdir()))}
    db.execute('INSERT INTO snapshot VALUES (?,?)',('summary',json.dumps(result)))
    db.commit();assert db.execute('PRAGMA integrity_check').fetchone()[0]=='ok';db.close()
    pending.replace(OUT/'snapshot.sqlite3')
    (OUT/'manifest.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps(result,ensure_ascii=False))

if __name__=='__main__':main()
