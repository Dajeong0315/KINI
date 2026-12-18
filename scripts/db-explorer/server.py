"""Serve only the local snapshot, with read-only SQLite and no remote DB access."""
import argparse
import json
import mimetypes
import re
import sqlite3
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs,urlsplit

HERE=Path(__file__).resolve().parent
OUT=HERE.parents[1]/'output/db-explorer'

def catalog_snapshot(snapshot, tables):
    """Adapt collection metadata for the viewer without rewriting either DB."""
    result = dict(snapshot)
    schema_names = sorted({table['schema'] for table in tables})
    if not result.get('schemas'):
        result['schemas'] = [{'name': name} for name in schema_names]
    if result.get('summary') is None:
        result['summary'] = {
            'schemas': len(schema_names), 'relations': len(tables),
            'columns': sum(table['columns'] for table in tables),
            'rows': sum(table['count'] for table in tables),
        }
    if isinstance(result.get('notes'), str):
        result['notes'] = [result['notes']]
    elif result.get('notes') is None:
        result['notes'] = []
    return result


class Handler(BaseHTTPRequestHandler):
    def send(self,content,kind,status=200):
        if isinstance(content,(dict,list)):
            content=json.dumps(content,ensure_ascii=False,allow_nan=False).encode('utf-8');kind='application/json; charset=utf-8'
        if isinstance(content,str):content=content.encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type',kind)
        self.send_header('Content-Length',str(len(content)))
        self.send_header('X-Content-Type-Options','nosniff')
        self.send_header('Cache-Control','no-store')
        self.send_header('Content-Security-Policy',"default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        self.end_headers();self.wfile.write(content)

    def do_GET(self):
        if self.headers.get('Host') not in {f'127.0.0.1:{self.server.server_port}',f'localhost:{self.server.server_port}'}:
            return self.send({'error':'로컬 주소로 열어 주세요.'},'',403)
        parsed=urlsplit(self.path);params=parse_qs(parsed.query)
        try:
            if parsed.path in ['/','/index.html','/app.js','/style.css']:
                path=HERE/('index.html' if parsed.path=='/' else parsed.path[1:])
                return self.send(path.read_bytes(),mimetypes.guess_type(path.name)[0] or 'text/plain')
            if parsed.path.startswith('/binary/'):
                digest=parsed.path.removeprefix('/binary/')
                if not re.fullmatch('[0-9a-f]{64}',digest):return self.send({'error':'잘못된 파일 경로입니다.'},'',400)
                body=(OUT/'binary'/digest).read_bytes()
                mime='image/webp' if body[:4]==b'RIFF' and body[8:12]==b'WEBP' else 'application/octet-stream'
                return self.send(body,mime)
            if not parsed.path.startswith('/api/'):return self.send({'error':'없는 경로입니다.'},'',404)
            local=OUT/'snapshot.accounts-local.sqlite3'
            selected=OUT/'snapshot.sqlite3' if params.get('source',['local'])[0]=='original' or not local.exists() else local
            with sqlite3.connect(selected.as_uri()+'?mode=ro',uri=True) as db:
                db.row_factory=sqlite3.Row;db.execute('PRAGMA query_only=ON')
                if parsed.path=='/api/catalog':
                    snapshot={r['key']:json.loads(r['value']) for r in db.execute('SELECT key,value FROM snapshot')}
                    assert snapshot['project_ref']=='rgmtyjsmojsfqzdzawvu'
                    tables=[]
                    for row in db.execute('SELECT * FROM relations ORDER BY schema_name,table_name'):
                        m=json.loads(row['metadata']);tables.append({'id':row['id'],'schema':row['schema_name'],'name':row['table_name'],'count':row['row_count'],'status':row['status'],'masked':bool(row['masked']),'kind':m['kind'],'columns':len(m['columns'] or []),'comment':m['comment']})
                    return self.send({'snapshot':catalog_snapshot(snapshot, tables),'tables':tables},'')
                if parsed.path=='/api/table':
                    rid=int(params.get('id',['0'])[0]);page=int(params.get('page',['1'])[0]);size=int(params.get('size',['25'])[0]);query=params.get('q',[''])[0]
                    if rid<=0 or page<=0 or size not in {25,50,100} or len(query)>500:raise ValueError()
                    record=db.execute('SELECT * FROM relations WHERE id=?',(rid,)).fetchone()
                    if not record:return self.send({'error':'테이블을 찾을 수 없습니다.'},'',404)
                    where='relation_id=?';values=[rid]
                    if query:where+=' AND instr(lower(body),lower(?))>0';values.append(query)
                    count=db.execute('SELECT count(*) FROM records WHERE '+where,values).fetchone()[0] if query else record['row_count']
                    last=max(1,(count+size-1)//size);page=min(page,last)
                    rows=[{'ordinal':r['ordinal'],'data':json.loads(r['body'])} for r in db.execute('SELECT ordinal,body FROM records WHERE '+where+' ORDER BY ordinal LIMIT ? OFFSET ?',values+[size,(page-1)*size])]
                    metadata=json.loads(record['metadata'])
                    if selected==local and record['schema_name']=='kini_private' and record['table_name'] in {'accounts','members'}:
                        codebook=HERE.parents[1]/'app/config/codebooks'/(record['table_name']+'.json')
                        metadata['codebook']=json.loads(codebook.read_text(encoding='utf-8'))
                    return self.send({'id':rid,'metadata':metadata,'total':record['row_count'],'filtered':count,'page':page,'pages':last,'size':size,'status':record['status'],'masked':bool(record['masked']),'rows':rows},'')
                return self.send({'error':'없는 API입니다.'},'',404)
        except (ValueError,TypeError):self.send({'error':'조회 조건을 확인해 주세요.'},'',400)
        except FileNotFoundError:self.send({'error':'로컬 스냅샷 또는 파일이 없습니다.'},'',404)
        except Exception:self.send({'error':'로컬 스냅샷을 읽지 못했습니다.'},'',500)

    def do_POST(self):self.send({'error':'조회 전용 화면입니다.'},'',405)
    do_PUT=do_PATCH=do_DELETE=do_POST
    def log_message(self,*args):pass

def main():
    parser=argparse.ArgumentParser();parser.add_argument('--port',type=int,default=8880);args=parser.parse_args()
    assert (OUT/'snapshot.sqlite3').is_file(),'Build the local snapshot first.'
    server=ThreadingHTTPServer(('127.0.0.1',args.port),Handler)
    print(f'LG_KINI local read-only explorer http://127.0.0.1:{server.server_port}',flush=True)
    server.serve_forever()

if __name__=='__main__':main()
