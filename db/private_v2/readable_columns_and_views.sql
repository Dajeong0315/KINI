-- Add typed, automatically synchronized reading columns; preserve all source data.
-- No persistent tables, ID replacements, access grants or JSON deletions.
BEGIN;
SET LOCAL lock_timeout='5s';
SET LOCAL statement_timeout='60s';
SET LOCAL timezone='Asia/Seoul';
SELECT pg_advisory_xact_lock(1263095369,81204);

CREATE TEMP TABLE readable_source_fingerprints (
 table_name text PRIMARY KEY, row_count bigint, fingerprint text
) ON COMMIT DROP;
DO $before$
DECLARE t text;
BEGIN
 FOREACH t IN ARRAY ARRAY['accounts','members','inventory_items','inventory_events','recommendations','cooking_sessions','meals','operation_logs','fridges'] LOOP
  IF to_regclass('kini_private.'||t) IS NOT NULL THEN
   IF EXISTS(SELECT 1 FROM pg_attribute WHERE attrelid=to_regclass('kini_private.'||t)
    AND attname='display_no' AND NOT attisdropped) THEN
    RAISE EXCEPTION 'readable_columns_already_exist';
   END IF;
   EXECUTE format('LOCK TABLE kini_private.%I IN ACCESS EXCLUSIVE MODE',t);
   EXECUTE format('INSERT INTO readable_source_fingerprints SELECT %L,count(*),md5(coalesce(string_agg(to_jsonb(x)::text,'''' ORDER BY to_jsonb(x)::text),'''')) FROM kini_private.%I x',t,t);
  END IF;
 END LOOP;
END;
$before$;

SET LOCAL ROLE kini_migrator;
SET LOCAL search_path=kini_private,pg_catalog;
DO $numbers$
DECLARE t text;
BEGIN
 FOREACH t IN ARRAY ARRAY['accounts','members','inventory_items','inventory_events','recommendations','cooking_sessions','meals','operation_logs'] LOOP
  IF to_regclass('kini_private.'||t) IS NOT NULL THEN
   EXECUTE format('ALTER TABLE kini_private.%I ADD COLUMN display_no bigint GENERATED ALWAYS AS IDENTITY UNIQUE',t);
   EXECUTE format('COMMENT ON COLUMN kini_private.%I.display_no IS %L',t,
    '사람이 읽는 짧은 번호. 행마다 고정되며 실제 UUID와 기존 연결은 유지합니다.');
  END IF;
 END LOOP;
END;
$numbers$;

ALTER TABLE members
 ADD COLUMN height_cm numeric GENERATED ALWAYS AS ((profile->>'height_cm')::numeric) STORED,
 ADD COLUMN weight_kg numeric GENERATED ALWAYS AS ((profile->>'weight_kg')::numeric) STORED,
 ADD COLUMN activity_level text GENERATED ALWAYS AS (profile->>'activity_level') STORED,
 ADD COLUMN reference_sex text GENERATED ALWAYS AS (profile->>'reference_sex') STORED,
 ADD CONSTRAINT readable_height_check CHECK(height_cm IS NULL OR (finite_nonnegative(height_cm) AND height_cm>0)),
 ADD CONSTRAINT readable_weight_check CHECK(weight_kg IS NULL OR (finite_nonnegative(weight_kg) AND weight_kg>0));

DO $targets$
DECLARE nutrient text; col text;
BEGIN
 FOREACH nutrient IN ARRAY ARRAY['energy_kcal','protein_g','carbohydrate_g','fat_g','sodium_mg','sugar_g','dietary_fiber_g'] LOOP
  col:='target_'||nutrient;
  EXECUTE format('ALTER TABLE members ADD COLUMN %I numeric GENERATED ALWAYS AS ((nutrition_targets->%L->>''amount'')::numeric) STORED',col,nutrient);
  EXECUTE format('ALTER TABLE members ADD COLUMN %I text GENERATED ALWAYS AS (nutrition_targets->%L->>''source'') STORED',col||'_source',nutrient);
  EXECUTE format('ALTER TABLE members ADD CONSTRAINT %I CHECK(%I IS NULL OR finite_nonnegative(%I))',col||'_check',col,col);
  EXECUTE format('COMMENT ON COLUMN members.%I IS %L',col,
   '자동 조회컬럼: 기존 영양 목표를 일반 숫자로 표시합니다. 원본 nutrition_targets를 수정하면 자동 반영되며 직접 수정하지 않습니다.');
 END LOOP;
END;
$targets$;

ALTER TABLE inventory_items
 ADD COLUMN weight_g numeric GENERATED ALWAYS AS ((weight_info->>'grams')::numeric) STORED,
 ADD COLUMN weight_status text GENERATED ALWAYS AS (weight_info->>'status') STORED,
 ADD COLUMN weight_source text GENERATED ALWAYS AS (weight_info->>'source') STORED,
 ADD CONSTRAINT readable_stock_weight_check CHECK(weight_g IS NULL OR finite_nonnegative(weight_g));

ALTER TABLE cooking_sessions
 ADD COLUMN recipe_id text GENERATED ALWAYS AS (recipe_ref->>'id') STORED,
 ADD COLUMN recipe_source text GENERATED ALWAYS AS (recipe_ref->>'source') STORED,
 ADD COLUMN recipe_version text GENERATED ALWAYS AS (recipe_ref->>'version') STORED;

COMMENT ON COLUMN members.height_cm IS '키(cm). 원본 profile 변경 시 자동 반영되는 조회컬럼입니다.';
COMMENT ON COLUMN members.weight_kg IS '몸무게(kg). 원본 profile 변경 시 자동 반영되는 조회컬럼입니다.';
COMMENT ON COLUMN members.activity_level IS '활동량. 원본 profile 변경 시 자동 반영됩니다.';
COMMENT ON COLUMN members.reference_sex IS '영양 기준 적용 성별. 원본 profile 변경 시 자동 반영됩니다.';
COMMENT ON COLUMN inventory_items.weight_g IS '재고 중량(g). 미확인은 NULL이며 weight_info 변경 시 자동 반영됩니다.';
COMMENT ON COLUMN inventory_items.weight_status IS 'exact=확인, estimated=추정, unknown=미확인. 자동 조회컬럼입니다.';
COMMENT ON COLUMN inventory_items.weight_source IS '중량·환산 출처. 자동 조회컬럼입니다.';
COMMENT ON COLUMN cooking_sessions.recipe_id IS '공통 레시피 ID. 원본 recipe_ref 변경 시 자동 반영됩니다.';
COMMENT ON COLUMN cooking_sessions.recipe_source IS '공통 레시피 출처. 자동 조회컬럼입니다.';
COMMENT ON COLUMN cooking_sessions.recipe_version IS '적용한 레시피 버전. 자동 조회컬럼입니다.';

CREATE VIEW member_profiles_view WITH(security_invoker=true,security_barrier=true) AS
SELECT m.data_label AS "자료구분",m.display_no AS "가족번호",a.household_name AS "가정",
 m.name AS "가족",m.age AS "나이",m.height_cm AS "키_cm",m.weight_kg AS "몸무게_kg",
 m.activity_level AS "활동량",m.reference_sex AS "영양기준_성별",
 CASE m.allergy_status WHEN 'none' THEN '없음' WHEN 'declared' THEN '있음' ELSE '미확인' END AS "알레르기상태",
 (SELECT string_agg(x,', ' ORDER BY x) FROM jsonb_array_elements_text(m.allergies) x) AS "알레르기",
 (SELECT string_agg(x->>'value',', ' ORDER BY x->>'value')
  FROM jsonb_array_elements(coalesce(m.preferences->'food','[]')) x WHERE x->>'kind'='like') AS "좋아하는것",
 (SELECT string_agg(x->>'value',', ' ORDER BY x->>'value')
  FROM jsonb_array_elements(coalesce(m.preferences->'food','[]')) x WHERE x->>'kind'='dislike') AS "기피하는것",
 (SELECT string_agg(x->>'value',', ' ORDER BY x->>'value')
  FROM jsonb_array_elements(coalesce(m.preferences->'food','[]')||coalesce(m.preferences->'health_constraints','[]')) x
  WHERE x->>'kind' IN ('health_condition','nutrition_goal','strategy')) AS "건강목표_관심사항",
 m.target_energy_kcal AS "열량목표_kcal",m.target_protein_g AS "단백질목표_g",
 m.target_carbohydrate_g AS "탄수화물목표_g",m.target_fat_g AS "지방목표_g",
 m.target_sodium_mg AS "나트륨목표_mg",m.target_sugar_g AS "당류목표_g",
 m.target_dietary_fiber_g AS "식이섬유목표_g"
FROM members m JOIN accounts a ON a.id=m.account_id;

CREATE VIEW recommendation_candidates_view WITH(security_invoker=true,security_barrier=true) AS
SELECT r.data_label AS "자료구분",r.display_no AS "추천번호",a.household_name AS "가정",
 (SELECT string_agg(m.name,', ' ORDER BY m.display_no)
  FROM jsonb_array_elements_text(r.participant_ids) p
  JOIN members m ON m.id=p::uuid AND m.account_id=r.account_id) AS "참여가족",
 (x.item->>'rank')::integer AS "순위",x.item->>'name' AS "메뉴",
 x.item->>'reason' AS "추천이유",
 coalesce(x.item->>'id'=r.selected_candidate_id::text,false) AS "선택여부",
 x.item->'recipe_ref'->>'source' AS "레시피출처",x.item->'recipe_ref'->>'id' AS "레시피ID",
 x.item->'recipe_ref'->>'version' AS "레시피버전",r.created_at AS "추천시각"
FROM recommendations r JOIN accounts a ON a.id=r.account_id
CROSS JOIN LATERAL jsonb_array_elements(r.candidates) WITH ORDINALITY x(item,line_no);

CREATE VIEW cooking_ingredients_view WITH(security_invoker=true,security_barrier=true) AS
SELECT c.data_label AS "자료구분",c.display_no AS "조리번호",a.household_name AS "가정",
 c.menu_name AS "메뉴",x.line_no AS "재료번호",x.item->>'name' AS "재료",
 (x.item->>'quantity')::numeric AS "사용량",x.item->>'unit' AS "단위",
 c.planned_servings AS "총조리인분",
 CASE c.status WHEN 'active' THEN '진행중' WHEN 'paused' THEN '일시정지'
  WHEN 'completed' THEN '완료' ELSE '취소' END AS "조리상태"
FROM cooking_sessions c JOIN accounts a ON a.id=c.account_id
CROSS JOIN LATERAL jsonb_array_elements(c.ingredients) WITH ORDINALITY x(item,line_no);

CREATE VIEW meal_nutrition_view WITH(security_invoker=true,security_barrier=true) AS
SELECT m.data_label AS "자료구분",m.display_no AS "식사번호",a.household_name AS "가정",
 p.name AS "가족",m.meal_date AS "식사날짜",
 CASE m.meal_slot WHEN 'breakfast' THEN '아침' WHEN 'lunch' THEN '점심' ELSE '저녁' END AS "끼니",
 x.line_no AS "메뉴번호",x.item->>'name' AS "메뉴",(x.item->>'quantity')::numeric AS "섭취량",
 CASE x.item->>'quantity_type' WHEN 'servings' THEN '인분' ELSE '전체요리비율' END AS "섭취단위",
 (x.item->'nutrition'->'energy_kcal'->>'amount')::numeric AS "열량_kcal",
 (x.item->'nutrition'->'protein_g'->>'amount')::numeric AS "단백질_g",
 (x.item->'nutrition'->'carbohydrate_g'->>'amount')::numeric AS "탄수화물_g",
 (x.item->'nutrition'->'fat_g'->>'amount')::numeric AS "지방_g",
 (x.item->'nutrition'->'sodium_mg'->>'amount')::numeric AS "나트륨_mg",
 (x.item->'nutrition'->'sugar_g'->>'amount')::numeric AS "당류_g",
 CASE WHEN NOT EXISTS(SELECT 1 FROM jsonb_each(x.item->'nutrition') n WHERE n.value->>'status'='pending')
  THEN '계산완료' WHEN NOT EXISTS(SELECT 1 FROM jsonb_each(x.item->'nutrition') n WHERE n.value->>'status'='calculated')
  THEN '반영대기' ELSE '일부반영대기' END AS "영양상태",
 (SELECT string_agg(DISTINCT n.value->>'reason',', ' ORDER BY n.value->>'reason')
  FROM jsonb_each(x.item->'nutrition') n WHERE n.value->>'status'='pending') AS "대기이유",
 CASE m.status WHEN 'draft' THEN '초안' WHEN 'confirmed' THEN '저장완료' ELSE '먹지않음' END AS "저장상태"
FROM meals m JOIN accounts a ON a.id=m.account_id
JOIN members p ON p.id=m.member_id AND p.account_id=m.account_id
CROSS JOIN LATERAL jsonb_array_elements(m.items) WITH ORDINALITY x(item,line_no);

COMMENT ON VIEW member_profiles_view IS '가족 프로필과 알레르기·취향·목표를 JSON 없이 읽는 창. 숫자와 NULL을 원값대로 표시합니다.';
COMMENT ON VIEW recommendation_candidates_view IS '추천된 메뉴 한 개가 한 줄. UUID 대신 짧은 추천번호와 가족 이름을 표시합니다.';
COMMENT ON VIEW cooking_ingredients_view IS '조리에 사용한 재료 한 개가 한 줄. 원본 ingredients를 읽으며 별도 사본을 저장하지 않습니다.';
COMMENT ON VIEW meal_nutrition_view IS '먹은 메뉴 한 개가 한 줄. 개인 섭취 영양은 NULL과 확인된 0을 구분합니다.';

-- Keep existing backend/Data API boundaries. App integration remains a separate task.
DO $permissions$
DECLARE v text; r text; seq record;
BEGIN
 FOREACH v IN ARRAY ARRAY['member_profiles_view','recommendation_candidates_view','cooking_ingredients_view','meal_nutrition_view'] LOOP
  EXECUTE format('REVOKE ALL ON kini_private.%I FROM PUBLIC',v);
  FOREACH r IN ARRAY ARRAY['anon','authenticated','service_role','kini_app'] LOOP
   IF EXISTS(SELECT 1 FROM pg_roles WHERE rolname=r) THEN
    EXECUTE format('REVOKE ALL ON kini_private.%I FROM %I',v,r);
   END IF;
  END LOOP;
 END LOOP;
END;
$permissions$;

RESET ROLE;
DO $after$
DECLARE t record; n bigint; h text;
 removed text[]:=ARRAY['display_no','height_cm','weight_kg','activity_level','reference_sex',
 'target_energy_kcal','target_energy_kcal_source','target_protein_g','target_protein_g_source',
 'target_carbohydrate_g','target_carbohydrate_g_source','target_fat_g','target_fat_g_source',
 'target_sodium_mg','target_sodium_mg_source','target_sugar_g','target_sugar_g_source',
 'target_dietary_fiber_g','target_dietary_fiber_g_source','weight_g','weight_status','weight_source',
 'recipe_id','recipe_source','recipe_version'];
BEGIN
 FOR t IN SELECT * FROM readable_source_fingerprints LOOP
  EXECUTE format('SELECT count(*),md5(coalesce(string_agg((to_jsonb(x)-$1)::text,'''' ORDER BY (to_jsonb(x)-$1)::text),'''')) FROM kini_private.%I x',t.table_name)
   INTO n,h USING removed;
  IF n<>t.row_count OR h<>t.fingerprint THEN RAISE EXCEPTION 'source_rows_changed_while_adding_readable_columns'; END IF;
 END LOOP;
END;
$after$;
NOTIFY pgrst,'reload schema';
SELECT 'readable_columns_and_four_views_created' AS status;
COMMIT;
