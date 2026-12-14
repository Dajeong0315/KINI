"""Build an atomic, idempotent SQL patch; no credentials or DB access."""
import hashlib,json
from pathlib import Path
import argparse

def build(replace_hash=None):
    path=Path(__file__).parent/'data/shrimp_broccoli_cream_pasta.json'
    spec=json.loads(path.read_text(encoding='utf8'))
    body=json.dumps(spec,ensure_ascii=False,separators=(',',':'))
    digest=hashlib.sha256(body.encode()).hexdigest()
    assert '$recipe$' not in body
    sql = """DO $patch$
DECLARE m jsonb := $recipe$"""+body+"""$recipe$::jsonb;
 r sources.releases.id%TYPE; lines jsonb; facts jsonb; n jsonb; g numeric; k text; section text; row record;
 keys text[]:=ARRAY['열량_kcal','단백질_g','탄수화물_g','지방_g','나트륨_mg','당류_g','식이섬유_g'];
BEGIN
 PERFORM pg_advisory_xact_lock(hashtextextended(m->>'id',0));
 IF EXISTS(SELECT 1 FROM public.recipes WHERE id=m->>'id') THEN
  IF NOT EXISTS(SELECT 1 FROM public.recipes WHERE id=m->>'id' AND cooking->>'구성해시'='"""+digest+"""') THEN
   RAISE EXCEPTION 'recipe_identity_collision';
  END IF;
  RETURN;
 END IF;
 SELECT a.release_id INTO STRICT r FROM sources.active_data_releases a JOIN sources.releases x ON x.id=a.release_id
 JOIN sources.registry s ON s.code=a.source_code WHERE a.source_code='10000recipe' AND a.release_status='published'
 AND x.status='published' AND s.rights_status='approved';
 lines:='[]'::jsonb; facts:=jsonb_build_object('기준량',1,'기준단위','serving');
 FOREACH k IN ARRAY keys LOOP facts:=facts||jsonb_build_object(k,0); END LOOP;
 FOR row IN SELECT e.value AS line,i.nutrition FROM jsonb_array_elements(m->'ingredients') e
 LEFT JOIN public.ingredients i ON i.id=e.value->>'id' LOOP
  n:=row.nutrition; g:=(row.line->>'grams')::numeric;
  IF n IS NULL OR n->>'기준단위'<>'g' OR (n->>'기준량')::numeric<=0 THEN RAISE EXCEPTION 'ingredient_basis_missing'; END IF;
  FOREACH k IN ARRAY keys LOOP
   IF n->>k IS NULL THEN RAISE EXCEPTION 'ingredient_nutrient_missing'; END IF;
   facts:=facts||jsonb_build_object(k,(facts->>k)::numeric+(n->>k)::numeric*g/(n->>'기준량')::numeric/(m->>'servings')::numeric);
  END LOOP;
  section:=CASE WHEN row.line->>'role'='main' THEN '주재료' ELSE '소스·부재료' END;
  lines:=lines||jsonb_build_array(jsonb_build_object('항목유형','section','이름',section),
    jsonb_build_object('식자재ID',row.line->>'id','이름',row.line->>'name','중량_g',g,'수량',g,'단위','g',
      '연결상태','operator_reviewed','계량상태','reviewed_portion','원문',(row.line->>'name')||' '||g::text||'g (시연 조정량)'));
 END LOOP;
 INSERT INTO sources.source_records(release_id,external_id,kind,payload_json,payload_sha256)
 VALUES(r,m->>'external_id','recipe',m,'"""+digest+"""');
 INSERT INTO public.recipes(id,name,category,nutrition,ingredients,cooking,release_id,external_id,servings,estimated_cook_time_minutes,cooking_steps,ingredients_text)
 VALUES(m->>'id',m->>'name','일품',facts,lines,
  jsonb_build_object('출처',m->>'source_url','원제',m->>'source_title','구성근거',m->>'basis','구성해시','"""+digest+"""',
   '영양추정',jsonb_build_object('status','estimated','basis','ingredient_database_representative_values'),'음식유형','western'),
  r,m->>'external_id',(m->>'servings')::numeric,(m->>'minutes')::int,m->'steps',
  (SELECT string_agg(e.value->>'name',' ') FROM jsonb_array_elements(m->'ingredients') e));
 INSERT INTO public.recipe_ingredients(recipe_id,line_no,ingredient_id,ingredient_name,original_text,quantity,unit,quantity_g,mapping_status)
 SELECT m->>'id',e.ordinality,e.value->>'id',e.value->>'name',(e.value->>'name')||' (시연 조정량)',
 (e.value->>'grams')::numeric,'g',(e.value->>'grams')::numeric,'operator_reviewed'
 FROM jsonb_array_elements(m->'ingredients') WITH ORDINALITY e;
END $patch$;
SELECT id,name,jsonb_array_length(ingredients) AS ingredient_entries FROM public.recipes WHERE id='kini:shrimp-broccoli-cream-pasta-v1';
"""

    if replace_hash:
        if len(replace_hash)!=64 or any(c not in '0123456789abcdef' for c in replace_hash):
            raise ValueError('Expected a lowercase SHA256 of the prior reviewed recipe')
        sql=sql.replace("AND cooking->>'구성해시'='"+digest+"'", "AND cooking->>'구성해시' IN ('"+digest+"','"+replace_hash+"')")
        sql=sql.replace("  RETURN;", "  IF EXISTS(SELECT 1 FROM public.recipes WHERE id=m->>'id' AND cooking->>'구성해시'='"+digest+"') THEN RETURN; END IF;")
        sql=sql.replace(" VALUES(r,m->>'external_id','recipe',m,'"+digest+"');", " VALUES(r,m->>'external_id','recipe',m,'"+digest+"') ON CONFLICT(release_id,external_id) DO UPDATE SET payload_json=EXCLUDED.payload_json,payload_sha256=EXCLUDED.payload_sha256;")
        sql=sql.replace("(SELECT string_agg(e.value->>'name',' ') FROM jsonb_array_elements(m->'ingredients') e));", "(SELECT string_agg(e.value->>'name',' ') FROM jsonb_array_elements(m->'ingredients') e)) ON CONFLICT(id) DO UPDATE SET nutrition=EXCLUDED.nutrition,ingredients=EXCLUDED.ingredients,cooking=EXCLUDED.cooking,cooking_steps=EXCLUDED.cooking_steps,ingredients_text=EXCLUDED.ingredients_text;")
        sql=sql.replace(" FROM jsonb_array_elements(m->'ingredients') WITH ORDINALITY e;", " FROM jsonb_array_elements(m->'ingredients') WITH ORDINALITY e ON CONFLICT(recipe_id,line_no) DO UPDATE SET ingredient_id=EXCLUDED.ingredient_id,ingredient_name=EXCLUDED.ingredient_name,original_text=EXCLUDED.original_text,quantity=EXCLUDED.quantity,unit=EXCLUDED.unit,quantity_g=EXCLUDED.quantity_g,mapping_status=EXCLUDED.mapping_status;")
    return sql


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('output',type=Path);parser.add_argument('--replace-hash');args=parser.parse_args()
    args.output.parent.mkdir(parents=True,exist_ok=True);args.output.write_text(build(args.replace_hash),encoding='utf8')
    print('Recipe SQL generated; no database writes.')
