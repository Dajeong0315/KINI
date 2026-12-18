'use strict';
const $=id=>document.getElementById(id);
const esc=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const number=n=>Number(n).toLocaleString('ko-KR');
const originalMode=new URLSearchParams(location.search).get('source')==='original';
let catalog,activeSchema='kini_private',activeId=null,activeTab='data',current=null,page=1,size=25,query='',selectedRow=null,request=null,searchTimer;
function message(text){$('notice').textContent=text;}
async function read(path,signal){if(originalMode)path+=(path.includes('?')?'&':'?')+'source=original';const res=await fetch(path,{signal,cache:'no-store'});const value=await res.json();if(!res.ok)throw Error(value.error||'로컬 데이터를 읽지 못했습니다.');return value;}
function tableLabel(t){return ['v','m'].includes(t.kind)?'뷰':'테이블';}
function renderTree(){
 const filter=$('table-search').value.trim().toLowerCase();
 $('schema-tree').innerHTML=catalog.snapshot.schemas.map(s=>{
  const all=catalog.tables.filter(t=>t.schema===s.name),matched=all.filter(t=>s.name.toLowerCase().includes(filter)||t.name.toLowerCase().includes(filter));
  if(filter&&!matched.length&&!s.name.toLowerCase().includes(filter))return '';
  return `<section class="schema-group"><button class="schema-button ${s.name===activeSchema?'active':''}" data-schema="${esc(s.name)}">${esc(s.name)}<span>${all.length}개</span></button>${(s.name===activeSchema||filter)?matched.map(t=>`<button class="table-button ${t.id===activeId?'selected':''}" data-table="${t.id}"><span class="kind-dot">${tableLabel(t)==='뷰'?'◇':'▦'}</span><span>${esc(t.name)}</span><span class="count">${number(t.count)}</span></button>`).join(''):''}</section>`;
 }).join('');
 $('schema-tree').querySelectorAll('[data-schema]').forEach(b=>b.onclick=()=>selectSchema(b.dataset.schema));
 $('schema-tree').querySelectorAll('[data-table]').forEach(b=>b.onclick=()=>selectTable(Number(b.dataset.table)));
}
function showOverview(){
 clearTimeout(searchTimer);if(request)request.abort();closeDetail();activeId=null;current=null;renderTree();
 $('table-view').hidden=true;$('overview').hidden=false;$('breadcrumb').textContent='LG_KINI / 모든 스키마';$('table-title').textContent='스키마 둘러보기';message('');
}
function selectSchema(schema){activeSchema=schema;renderTree();const first=catalog.tables.find(t=>t.schema===schema);if(first)selectTable(first.id);else{showOverview();$('table-title').textContent=schema;$('breadcrumb').textContent='LG_KINI / '+schema;message('이 스키마에는 테이블·뷰가 없습니다.');}}
function selectTable(id){clearTimeout(searchTimer);const t=catalog.tables.find(t=>t.id===id);if(!t)return;activeId=id;activeSchema=t.schema;query='';page=1;$('row-search').value='';closeDetail();renderTree();loadTable();}
async function loadTable(){
 if(request)request.abort();request=new AbortController();const pending=request;
 message('로컬 스냅샷을 읽고 있습니다.');
 try{
  const result=await read(`/api/table?id=${activeId}&page=${page}&size=${size}&q=${encodeURIComponent(query)}`,pending.signal);
  if(pending!==request)return;current=result;page=result.page;closeDetail();
  $('overview').hidden=true;$('table-view').hidden=false;
  $('breadcrumb').textContent=`LG_KINI / ${result.metadata.schema} / ${tableLabel(result.metadata)}`;
  $('table-title').textContent=result.metadata.name;
  $('table-comment').textContent=result.metadata.comment||'DB에 등록된 테이블 설명이 없습니다.';
  message(result.masked?'비밀번호·인증 토큰·비밀값과 민감할 수 있는 SQL 텍스트는 [보호값 생략]으로 표시합니다.':result.status==='완료'?'':`수집 상태: ${result.status}`);
  renderData();renderColumns();renderConstraints();switchTab(activeTab);
 }catch(e){if(e.name!=='AbortError')message(e.message);}
}
function cellPreview(v){
 if(v===null)return '<span class="null">NULL</span>';
 if(v==='')return '<span class="empty-value">빈 문자열 ""</span>';
 if(v==='[보호값 생략]')return '<span class="masked">보호값 생략</span>';
 if(v&&typeof v==='object'){
  if(v.$local_binary)return `<span class="json-badge">바이너리 ${number(v.bytes)} B</span>`;
  if(Array.isArray(v))return `<span class="json-badge">배열 [${v.length}]</span> ${esc(v.slice(0,3).map(x=>typeof x==='object'?'…':String(x)).join(', '))}`;
  const keys=Object.keys(v);return `<span class="json-badge">객체 {${keys.length}}</span> ${esc(keys.slice(0,3).join(', '))}`;
 }
 return esc(String(v));
}
function renderData(){
 const cols=current.metadata.columns||[];
 $('row-count').textContent=query?`검색 ${number(current.filtered)} / 전체 ${number(current.total)}행`:`전체 ${number(current.total)}행`;
 $('page-status').textContent=`${number(current.page)} / ${number(current.pages)} 페이지`;$('prev-page').disabled=page<=1;$('next-page').disabled=page>=current.pages;
 if(!current.rows.length){$('data-grid').innerHTML=`<div class="empty-state">${query?'검색 결과가 없습니다.':'저장된 행이 없습니다.'}</div>`;return;}
 $('data-grid').innerHTML=`<table><thead><tr><th>행</th>${cols.map(c=>`<th>${esc(c.name)}<small>${esc(c.type)}</small></th>`).join('')}</tr></thead><tbody>${current.rows.map((row,index)=>`<tr data-row="${index}"><td>${number(row.ordinal)}</td>${cols.map((c,col)=>`<td class="cell"><button data-cell-row="${index}" data-cell-col="${col}" aria-label="${row.ordinal}행 ${esc(c.name)} 상세">${Object.hasOwn(row.data,c.name)?cellPreview(row.data[c.name]):'<span class="masked">미수집</span>'}</button></td>`).join('')}</tr>`).join('')}</tbody></table>`;
 $('data-grid').querySelectorAll('[data-cell-row]').forEach(b=>b.onclick=()=>{
  selectedRow=current.rows[Number(b.dataset.cellRow)];const column=cols[Number(b.dataset.cellCol)];
  showDetail(selectedRow.data[column.name],column.name);
  $('data-grid').querySelectorAll('tr.selected').forEach(r=>r.classList.remove('selected'));
  b.closest('tr').classList.add('selected');
 });
}
function renderColumns(){
 const m=current.metadata;
 $('column-grid').innerHTML=`<table><thead><tr><th>순서</th><th>컬럼</th><th>자료형</th><th>필수</th><th>기본값·생성식</th><th>주석</th></tr></thead><tbody>${(m.columns||[]).map((c,i)=>`<tr><td>${i+1}</td><td><strong>${esc(c.name)}</strong></td><td><code>${esc(c.type)}</code></td><td>${c.not_null?'필수':'NULL 허용'}</td><td>${c.default_sql===null?'<span class="null">없음</span>':`<code>${esc(c.default_sql)}</code>`}</td><td>${esc(c.comment||'—')}</td></tr>`).join('')}</tbody></table>`;
 const revision=catalog.snapshot.local_revision;
 if(revision&&m.schema==='kini_private'&&m.name==='accounts')$('column-grid').insertAdjacentHTML('beforeend',`<article class="definition-note"><h3>settings: household_meals</h3><pre>${esc(JSON.stringify(revision.settings_defaults,null,2))}</pre><p>meal_type: breakfast / lunch / dinner. enabled: whether the household normally eats this meal. meal_time: HH:mm, Asia/Seoul. Notification grace period: 60 minutes. Runtime notification logic is not implemented by this local snapshot.</p></article>`);
 if(revision&&m.schema==='kini_private'&&m.name==='members')$('column-grid').insertAdjacentHTML('beforeend',`<article class="definition-note"><h3>개인 동의 JSON · 기본값 []</h3><p>${revision.consent_fields.map(esc).join(' / ')}</p><p>실제 확인 전 항목을 만들지 않습니다. method와 중복 member_id는 넣지 않습니다.</p></article>`);
 if(m.codebook){
  const book=m.codebook;
  $('column-grid').insertAdjacentHTML('beforeend',`<article class="definition-note"><h3>공통 코드표 · v${esc(book.version)}</h3><p>${esc(m.codebook_path)}</p><p>현재는 로컬 검토안입니다. 운영 API·추천 로직에는 적용하지 않았습니다.</p>${Object.entries(book.fields).map(([path,field])=>`<details><summary>${esc(path)} — ${esc(field.description||'항목 정의')}</summary><pre>${esc(JSON.stringify(field,null,2))}</pre></details>`).join('')}</article>`);
 }
}
function renderConstraints(){
 const m=current.metadata;
 $('constraint-list').innerHTML=`<article><h3>행 접근 설정</h3><p>RLS ${m.rls?'활성':'비활성'} / FORCE RLS ${m.force_rls?'활성':'비활성'}</p><small>스냅샷 생성 시점의 실제 설정입니다. 이 화면은 권한을 변경하지 않습니다.</small></article>`+(m.constraints||[]).map(c=>`<article><h3>${esc(c.name)} <small>${esc(({p:'기본키',f:'외래키',u:'고유값',c:'검증',x:'배제'})[c.type]||c.type)}</small></h3><pre>${esc(c.definition)}</pre></article>`).join('');
}
function switchTab(tab){activeTab=tab;for(const name of ['data','columns','relations']){$(name+'-panel').hidden=name!==tab;document.querySelector(`[data-tab="${name}"]`).setAttribute('aria-selected',String(name===tab));}}
function closeDetail(){$('detail').hidden=true;document.body.classList.remove('detail-open');}
function scalar(value,label){const div=document.createElement('div');div.className='json-scalar';if(label!==null){const key=document.createElement('span');key.className='json-key';key.textContent=label;div.append(key);}const span=document.createElement('span');span.className='json-value';span.textContent=value===null?'NULL':value===''?'빈 문자열 ""':typeof value==='string'?value:JSON.stringify(value);if(value===null)span.classList.add('null');div.append(span);return div;}
function tree(value,label,depth=0){
 if(value===null||typeof value!=='object')return scalar(value,label);
 if(value.$local_binary){
  const block=document.createElement('div');block.className='json-binary';block.append(scalar(`${number(value.bytes)} 바이트`,label));
  if(value.mime==='image/webp'){const img=document.createElement('img');img.alt='DB에 저장된 이미지 미리보기';img.loading='lazy';img.src='/binary/'+encodeURIComponent(value.$local_binary);block.append(img);}return block;
 }
 const array=Array.isArray(value),entries=Object.entries(value),details=document.createElement('details');details.className='json-tree';const summary=document.createElement('summary');summary.textContent=`${label===null?'':label+' '}${array?'배열 ['+entries.length+']':'객체 {'+entries.length+'}'}`;details.append(summary);
 const children=document.createElement('div');children.className='children';details.append(children);let loaded=false;
 function populate(){if(loaded)return;loaded=true;let offset=0;function more(){const stop=Math.min(offset+100,entries.length);for(;offset<stop;offset++){const [key,v]=entries[offset];children.append(tree(v,array?'['+key+']':key,depth+1));}if(offset<entries.length){const b=document.createElement('button');b.textContent=`다음 ${Math.min(100,entries.length-offset)}개 보기 (${entries.length-offset}개 남음)`;b.onclick=()=>{b.remove();more();};children.append(b);}else if(!entries.length){children.append(scalar(array?'빈 배열 []':'빈 객체 {}',null));}}more();}
 details.addEventListener('toggle',()=>{if(details.open)populate();});
 if(depth<1){details.open=true;populate();}return details;
}
function showDetail(value,column){
 $('detail').hidden=false;document.body.classList.add('detail-open');$('detail-path').textContent=`${current.metadata.schema}.${current.metadata.name} / ${selectedRow.ordinal}행`;
 $('detail-title').textContent=column;$('detail-value').replaceChildren(tree(value,null));
}
$('close-detail').onclick=closeDetail;$('show-full-row').onclick=()=>{if(selectedRow)showDetail(selectedRow.data,'행 전체');};
document.addEventListener('keydown',e=>{if(e.key==='Escape')closeDetail();});
$('overview-button').onclick=showOverview;
$('switch-source').onclick=()=>{const url=new URL(location.href);if(originalMode)url.searchParams.delete('source');else url.searchParams.set('source','original');if(current)url.searchParams.set('table',current.metadata.schema+'.'+current.metadata.name);location.assign(url.href);};
$('table-search').oninput=renderTree;
$('row-search').oninput=()=>{clearTimeout(searchTimer);searchTimer=setTimeout(()=>{query=$('row-search').value;page=1;loadTable();},250);};
$('page-size').onchange=()=>{size=Number($('page-size').value);page=1;loadTable();};
$('prev-page').onclick=()=>{if(page>1){page--;loadTable();}};$('next-page').onclick=()=>{if(page<current.pages){page++;loadTable();}};
document.querySelectorAll('[data-tab]').forEach(b=>b.onclick=()=>switchTab(b.dataset.tab));
async function start(){
 try{
  catalog=await read('/api/catalog');const s=catalog.snapshot,stats=s.summary;
  if(s.project_ref!=='rgmtyjsmojsfqzdzawvu')throw Error('LG_KINI 스냅샷이 아닙니다.');
  document.querySelector('.read-only').textContent=s.viewer_non_deployable_masked_copy?'현재 운영 조회본 · 마스킹 · 출처 일부':s.local_revision?'로컬 변경본 · Supabase 미적용':'Supabase 수집 원본 · 조회 전용';
  $('switch-source').textContent=originalMode?'로컬 변경본 보기':'Supabase 수집 원본';
  const checked=new Intl.DateTimeFormat('ko-KR',{dateStyle:'medium',timeStyle:'short',timeZone:'Asia/Seoul'}).format(new Date(s.checked_at));
  $('summary').innerHTML=`<span><strong>${number(stats.schemas)}</strong>스키마</span><span><strong>${number(stats.relations)}</strong>테이블·뷰</span><span><strong>${number(stats.columns)}</strong>컬럼</span><span><strong>${number(stats.rows)}</strong>테이블·뷰 행 합계</span><span class="time">${esc(checked)} KST 기준</span>`;
  $('schema-cards').innerHTML=s.schemas.map(schema=>{const tables=catalog.tables.filter(t=>t.schema===schema.name);return `<button class="schema-card" data-card="${esc(schema.name)}"><strong>${esc(schema.name)}</strong><span>테이블·뷰 ${tables.length}개 / ${number(tables.reduce((a,t)=>a+t.count,0))}행</span></button>`;}).join('');
  $('schema-cards').querySelectorAll('[data-card]').forEach(b=>b.onclick=()=>selectSchema(b.dataset.card));
  $('snapshot-notes').innerHTML='<ul>'+s.notes.map(n=>`<li>${esc(n)}</li>`).join('')+'</ul>';
  renderTree();showOverview();
  const requested=new URLSearchParams(location.search).get('table');
  if(requested){const found=catalog.tables.find(t=>t.schema+'.'+t.name===requested);if(found)selectTable(found.id);}
 }catch(e){$('table-title').textContent='스냅샷을 열지 못했습니다';message(e.message);}
}
start();
