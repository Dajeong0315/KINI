BEGIN READ ONLY;
SELECT '가짜·시연용' AS "자료구분",1 AS "순서",'accounts' AS "테이블",count(*) AS "예시 건수",
 string_agg(login_name||' / '||CASE WHEN active THEN '로그인 활성' ELSE '설명용·로그인 비활성' END,', ') AS "쉽게 읽는 내용"
FROM kini_private.accounts WHERE data_label='가짜·시연용'
UNION ALL SELECT '가짜·시연용',2,'members',count(*),string_agg(name||' / '||age||'세',', ')
FROM kini_private.members WHERE data_label='가짜·시연용'
UNION ALL SELECT '가짜·시연용',3,'inventory_items',count(*),string_agg(name||' / 잔량 '||trim_scale(quantity)||unit,', ')
FROM kini_private.inventory_items WHERE data_label='가짜·시연용'
UNION ALL SELECT '가짜·시연용',4,'inventory_events',count(*),
 string_agg(items->0->>'name'||': '||(items->0->>'before')||'→'||(items->0->>'after')||(items->0->>'unit'),' / ' ORDER BY created_at,event_type DESC)
FROM kini_private.inventory_events WHERE data_label='가짜·시연용'
UNION ALL SELECT '가짜·시연용',5,'recommendations',count(*),string_agg((candidates->0->>'name')||' 추천 / '||status,', ')
FROM kini_private.recommendations WHERE data_label='가짜·시연용'
UNION ALL SELECT '가짜·시연용',6,'cooking_sessions',count(*),string_agg(menu_name||' / '||trim_scale(planned_servings)||'인분 / '||status,', ')
FROM kini_private.cooking_sessions WHERE data_label='가짜·시연용'
UNION ALL SELECT '가짜·시연용',7,'meals',count(*),string_agg((items->0->>'name')||' / '||(items->0->>'quantity')||'인분 / '||status,', ')
FROM kini_private.meals WHERE data_label='가짜·시연용'
UNION ALL SELECT '가짜·시연용',8,'operation_logs',count(*),string_agg((details->>'설명')||' / '||status,', ')
FROM kini_private.operation_logs WHERE data_label='가짜·시연용'
ORDER BY "순서";
COMMIT;
