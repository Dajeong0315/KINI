"""Practical cooking estimates using prepared common ingredients (v3).
No network/database access. Source text is never modified.
"""
import argparse,json,math,re,unicodedata
from pathlib import Path
VERSION='lg_kini_practical_v3'
DURATION=re.compile(r'(?<![\d./])(?P<a>\d{1,4}(?:\.\d{1,2})?)\s*(?:(?P<u1>시간|분|초|일)?\s*[~〜∼～–—-]\s*(?P<b>\d{1,4}(?:\.\d{1,2})?)\s*)?(?P<u2>시간|분|초|일)(?![량과차째의])')
FACTOR={'초':1/60,'분':1,'시간':60,'일':1440}
COLD=re.compile(r'빙수|화채|샤벳|샤베트|소르베|소르벳|스무디|쉐이크|셰이크|에이드|펀치|모히또|라떼|두유|요거트|주스|쥬스|샹그리아')
PREP=re.compile(r'불린|불리|불려|불렸|재운|재워|재우|염지|핏물|해동|우려|우린|우러|절인|절여|절였|담가|담궈|담근|보관|저장|숙성|이후부터|후부터')
ACTIVE=[(r'씻|세척|헹구|물기를[ ]*(빼|제거)',1),
(r'썰|썬|다진|다져|다지|채[ ]*치|껍질|손질|자른|자르|토막',3),
(r'믹서|블렌더|갈아|간다|으깬|으깨',2),(r'섞|버무|무친|무쳐|혼합|양념|간을',1),
(r'반죽한다|반죽한|반죽하여|치댄|치대|믹싱',4),(r'빚|성형|모양|봉합|둥글리|밀대로|밀어[ ]*편',3),
(r'돌돌|말아|말고|감싼|감싸|채운|채워|속을[ ]*파',2),(r'접시|그릇|담아|담고|담는다|얹|올려|장식',1)]
# Source recipe external codes, not generated database IDs. These cases were
# inspected against the source stages; the SQL plan also verifies source hashes.
REVIEWED={
 '1091':(None,'1차60·중간15·2차40분 발효와 10분 굽기는 빵 자체의 필수 과정'),
 '1105':(None,'타르트 반죽 휴지60+20분과 굽기는 핵심 반죽 공정으로 유지'),
 '3184':(None,'식빵 발효120+15분·오븐40분 및 잼/성형 작업 유지'),
 '3185':(None,'식빵 발효120+15분·오븐30분 및 시럽/성형 작업 유지'),
 '3186':(None,'발효60+30분과 굽기30분 유지; 남은5분은 별도 시간으로 중복 합산하지 않음'),
 '3187':(None,'발효30+35+20+50분과 굽기12분이 필요한 수제 빵'),
 '3190':(None,'발효30+40+20+60분과 굽기16분을 유지'),
 '3192':(None,'27℃는 저온 숙성이 아님; 발효60+20+60분과 굽기15분 유지'),
 '3193':(None,'스콘 반죽 냉장휴지60분·굽기20분·성형 작업 유지'),
 '3194':(130,'명시되지 않은 1차발효30분 가정, 중간10·2차50·굽기25분과 반죽/성형15분'),
 '3197':(None,'1차40·중간10·2차30분 발효와 굽기15분 유지'),
 '3198':(120,'두 가지 속재료 준비25·1차발효30 가정·중간10·2차30·굽기15·여유10분'),
 '3203':(130,'비스킷 냉장휴지30분은 빵 1차발효60분과 병행; 중간15·2차15·굽기20분 유지'),
 '3204':(100,'원문3-40분은 상한40분 사용; 중간발효10 가정·2차20·굽기18·성형12분'),
 '3205':(None,'27~30℃의 발효60+60분과 굽기13+4분은 빵 자체 공정'),
 '3231':(None,'과일 젤리 자체의 90분 응고는 얼음 제조와 달라 유지'),
 '3682':(None,'발효30+15+20분과 굽기12분을 유지'),
 '3683':(145,'접기 후20분 휴지를 추가2회 반복하는 원문 반영: 휴지30+20×3·굽기30·성형/크림25분'),
 '3689':(65,'그릭요거트 토핑은 준비품 사용; 타르트 휴지30·굽기20·혼합/성형15분'),
 '606':(None,'갈비탕 본체를 약2시간 끓이는 원문 조리는 유지'),
}
def clean(t):return re.sub(r'\s+',' ',unicodedata.normalize('NFKC',t or '').replace('\\n',' ')).strip()
def thermal(s):
 for f,p in [('microwave',r'전자레인지|전자렌지'),('bake',r'오븐|에어프라이어|윗불|아랫불'),
 ('fry',r'튀긴다|튀겨|튀기|튀긴[ ]*뒤'),('steam',r'찐다|쪄|찌고|찌는|찜통|찜기'),
 ('braise',r'졸인다|졸여|조린다|조려|조리고|뭉근'),('blanch',r'데친다|데쳐|데치고|데친[ ]*뒤'),
 ('stir_fry',r'볶는다|볶아|볶고|볶다가|볶은[ ]*뒤'),('pan',r'굽는다|구워|굽고|부친다|부쳐|익힌다|익혀|익히고'),
 ('boil',r'삶는다|삶아[ ]|삶고|삶아준다|끓인다|끓여|끓이고|끓인[ ]*뒤|끓는[ ]*물')]:
  if re.search(p,s):return f
 return None
def estimate(r):
 name=r['name'];steps=[clean(s.get('설명','')) for s in r.get('cooking_steps',[])]
 if not any(steps):raise ValueError('Missing steps: '+name)
 text=' '.join(steps);cold=bool(COLD.search(name))
 bake=bool(re.search(r'이스트|효모|1차[ ]*발효|2차[ ]*발효',text))
 dessert=bool(re.search(r'푸딩|판나코타|양갱|젤리|테린|무스|케이크',name))
 ready_rice=bool(re.search(r'덮밥|볶음밥|김밥|주먹밥|초밥|쌈밥|아란치니',name))
 assumptions=set();review=set();seen=set();alloc=[];defaults={};explicit_families=set()
 active_total=heat_total=wait_total=0
 for i,s in enumerate(steps,1):
  if '★' in s:
   s,tip=s.split('★',1)
   if DURATION.search(tip) or thermal(tip):assumptions.add('optional_tip_preparation_excluded')
  content=re.sub(r'^\d+[.)]?[ ]*','',s)
  if content in seen:alloc.append([i,0,0,'duplicate_source_step']);continue
  seen.add(content);active=sum(n for p,n in ACTIVE if re.search(p,s)) or 1;family=thermal(s)
  beans=bool(re.search(r'팥|렌틸콩|메주콩|병아리콩|흰강낭콩|검은콩|완두콩|노란콩|서리태|녹두|대두',s) and re.search(r'삶는다|삶아|삶은[ ]*뒤|삶고|불린|불려|불렸',s))
  rice=ready_rice and bool(re.search(r'밥을[ ]*짓|밥솥|취사',s))
  ice=cold and bool(re.search(r'냉동|얼리|얼려|얼린다|얼린[ ]*뒤',s))
  cold_proof=bake and '발효' in s and bool(re.search(r'냉장|저온|하룻밤|반나절|(?<!\d)(?:[0-9]|10)[ ]*°?C',s)) and not family
  infusion=bool(re.search(r'우린|우려|우러',s)) and not family
  fermented_base=not bake and '발효' in s
  if beans:assumptions.add('cooked_beans_or_red_bean_paste_ready');active=max(1,active-1);family=None if family=='boil' else family
  if rice:assumptions.add('cooked_rice_ready');active=1;family=None
  if ice:assumptions.add('ice_or_frozen_base_ready');active=1
  if infusion:assumptions.add('brewed_or_infused_base_ready')
  if cold_proof:assumptions.add('cold_fermented_dough_ready')
  if fermented_base:assumptions.add('fermented_drink_base_ready')
  if '빙수' in name and re.search(r'경단|찹쌀|쑥가루',s):
   assumptions.add('ready_bingsu_rice_cake_topping');active=1;family=None
  if re.search(r'불리|불린|불려|불렸|해동|핏물|담가|담궈',s):assumptions.add('soaked_or_thawed_ingredients_ready')
  if re.search(r'숙성|절여|절인|재워|재운|염지|보관|후부터|이후부터',s) and not bake:assumptions.add('seasoned_or_matured_ingredients_ready')
  heat=wait=0;excluded=[]
  for m in DURATION.finditer(s):
   val=float(m['a'])*FACTOR[m['u1'] or m['u2']]
   if m['b']:val=max(val,float(m['b'])*FACTOR[m['u2']])
   after=s[m.end():m.end()+45];before=s[max(0,m.start()-16):m.start()];context=before+' '+after
   prep_next=PREP.search(after)
   heat_next=re.search(r'끓|삶|구워|굽|볶|튀|쪄|찌|익히|익혀|데쳐|데치|조려|졸여',after)
   wait_next=re.search(r'발효|휴지|굳|얼리|얼려|냉장',after)
   next_is_heat=bool(heat_next and (not wait_next or heat_next.start()<wait_next.start()))
   reason=None
   if re.match(r'\s*(마다|간격)',after):reason='repeat_interval'
   elif re.match(r'\s*(정도[ ]*)?남았',after):reason='remaining_time_not_extra'
   elif m['u2']=='일' or m['u1']=='일':reason='advance_maturation'
   elif ice:reason='prepared_ice_or_frozen_base'
   elif beans:reason='prepared_cooked_beans'
   elif rice:reason='prepared_cooked_rice'
   elif cold_proof:reason='prepared_cold_proofed_dough'
   elif fermented_base:reason='prepared_fermented_drink_base'
   elif infusion:reason='prepared_infused_base'
   elif prep_next and (not heat_next or prep_next.start()<heat_next.start()):reason='advance_ingredient_prep'
   elif re.search(r'불린|불려|재워|재운|숙성|해동|우려|절여|담가|담궈',before) and not thermal(after[:20]):reason='advance_ingredient_prep'
   if reason:excluded.append([round(val,3),reason]);continue
   if next_is_heat:heat+=val
   elif bake and re.search(r'발효|휴지',context):wait+=val
   elif dessert and not cold and re.search(r'냉장|냉동|굳|얼리|얼려|식혀|식힌',context):wait+=val
   elif re.search(r'반죽|크레이프|크레페',text) and re.search(r'휴지|둔다|냉장|굳',context):wait+=val
   else:heat+=val
  if re.search(r'하룻밤|밤새|하루|반나절',s) and not wait:assumptions.add('advance_overnight_prep_excluded')
  if not wait and bake and re.search(r'발효[ ]*(한다|시킨|시키|시켜|해|하여|하고|되|시|한다)',s) and not cold_proof:
   wait=30;review.add('bread_proof_duration_inferred')
  if not wait and dessert and not cold and re.search(r'냉장|냉동|굳힌다|얼린다|얼린[ ]*뒤',s) and not beans:
   wait=20;review.add('dessert_setting_duration_inferred')
  if family and not heat and not ice and not rice:
   budget={'microwave':4,'bake':20,'fry':8,'steam':15,'braise':20,'blanch':2,'stir_fry':7,'pan':8,'boil':12}[family]
   if family in ('boil','braise','steam'):
    if re.search(r'수육|갈비탕|삼계탕|편육',name):budget=40
    elif re.search(r'죽|리조또|리소토',name):budget=20
    elif re.search(r'국수|파스타|소바',name):budget=8
   defaults[family]=max(defaults.get(family,0),budget)
  if family and heat:explicit_families.add(family)
  active_total+=active;heat_total+=heat;wait_total+=wait
  alloc.append([i,active,round(heat+wait,3),excluded])
 ds=sorted((v for f,v in defaults.items() if f not in explicit_families),reverse=True)
 default_heat=ds[0]+sum(ds[1:])*.5 if ds else 0
 overlap=min(active_total*.25,heat_total*.25)
 minutes=max(5,5*math.ceil((active_total+heat_total+wait_total+default_heat-overlap+2)/5))
 result=dict(minutes=minutes,version=VERSION,scope='ready_common_ingredients_practical_meal_preparation',assumptions=sorted(assumptions),review=sorted(review),active_minutes=active_total,explicit_heat_minutes=round(heat_total,3),core_wait_minutes=round(wait_total,3),default_heat_minutes=default_heat,overlap_minutes=round(overlap,3),steps=alloc)
 if r.get('external_id') in REVIEWED:
  adjusted,note=REVIEWED[r['external_id']]
  result['source_stage_review']=note
  if adjusted is not None:
   result['review_adjustment_minutes']=adjusted-minutes;result['minutes']=adjusted
 return result
def main():
 p=argparse.ArgumentParser(description=__doc__);p.add_argument('snapshot',type=Path);p.add_argument('output',type=Path);a=p.parse_args()
 rows=json.loads(a.snapshot.read_text(encoding='utf-8'));result=[dict(external_id=r['external_id'],name=r['name'],before=r['estimated_cook_time_minutes'],**estimate(r)) for r in rows]
 a.output.write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
 print(json.dumps(dict(recipes=len(result),min=min(r['minutes'] for r in result),max=max(r['minutes'] for r in result),over_90=[dict(id=r['external_id'],name=r['name'],minutes=r['minutes']) for r in result if r['minutes']>=90]),ensure_ascii=False))
if __name__=='__main__':main()
