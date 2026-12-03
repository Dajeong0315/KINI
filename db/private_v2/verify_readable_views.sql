BEGIN READ ONLY;
SELECT '저장 테이블 수' AS "확인 항목",count(*)::text AS "결과"
FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
WHERE n.nspname='kini_private' AND c.relkind IN ('r','p')
UNION ALL SELECT '새 읽기용 뷰 수',count(*)::text
FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
WHERE n.nspname='kini_private' AND c.relkind='v'
AND c.relname IN ('member_profiles_view','recommendation_candidates_view','cooking_ingredients_view','meal_nutrition_view')
UNION ALL SELECT '뷰의 JSON·UUID 컬럼 수',count(*)::text
FROM information_schema.columns WHERE table_schema='kini_private'
AND table_name IN ('member_profiles_view','recommendation_candidates_view','cooking_ingredients_view','meal_nutrition_view')
AND udt_name IN ('json','jsonb','uuid')
UNION ALL SELECT '가족 뷰 행 수',count(*)::text FROM kini_private.member_profiles_view
UNION ALL SELECT '추천 메뉴 뷰 행 수',count(*)::text FROM kini_private.recommendation_candidates_view
UNION ALL SELECT '조리 재료 뷰 행 수',count(*)::text FROM kini_private.cooking_ingredients_view
UNION ALL SELECT '식사 영양 뷰 행 수',count(*)::text FROM kini_private.meal_nutrition_view
UNION ALL SELECT '권한을 유지하는 invoker 뷰 수',count(*)::text
FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
WHERE n.nspname='kini_private' AND c.relname IN ('member_profiles_view','recommendation_candidates_view','cooking_ingredients_view','meal_nutrition_view')
AND c.reloptions @> ARRAY['security_invoker=true'];
COMMIT;
