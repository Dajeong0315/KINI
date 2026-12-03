-- Run in the same isolated PostgreSQL session after the migration.
-- The estimator is temporary; this fixture never writes to a hosted project.
DO $test$
DECLARE r jsonb;
BEGIN
    r := pg_temp.lg_kini_recipe_elapsed_v2('찌기','반찬','[{"설명":"10분~15분 찐다."}]');
    ASSERT (r->>'step_total_minutes')::numeric=15, 'range must use upper bound';
    r := pg_temp.lg_kini_recipe_elapsed_v2('기타','반찬','[{"설명":"30분~1시간 숙성한다."}]');
    ASSERT (r->>'step_total_minutes')::numeric=60, 'mixed-unit range';
    r := pg_temp.lg_kini_recipe_elapsed_v2('기타','반찬','[{"설명":"1시간 30분 동안 끓인다."}]');
    ASSERT (r->>'step_total_minutes')::numeric=90, 'compound duration';
    r := pg_temp.lg_kini_recipe_elapsed_v2('기타','반찬','[{"설명":"30초간 데친다."}]');
    ASSERT (r->>'step_total_minutes')::numeric=0.5, 'seconds must convert to minutes';
    r := pg_temp.lg_kini_recipe_elapsed_v2('기타','반찬','[{"설명":"하루(24시간) 동안 절여준다."}]');
    ASSERT (r->>'step_total_minutes')::numeric=1440, 'qualitative and numeric duration must not double-count';
    r := pg_temp.lg_kini_recipe_elapsed_v2('기타','후식','[{"설명":"4~5시간 얼리면서 1시간마다 젓는다."}]');
    ASSERT (r->>'step_total_minutes')::numeric=300, 'repeat interval must be excluded';
    r := pg_temp.lg_kini_recipe_elapsed_v2('기타','후식','[{"설명":"냉동실에 얼리면서 1시간 마다 젓는다."}]');
    ASSERT (r->>'step_total_minutes')::numeric=0, 'interval is not total duration';
    ASSERT (r->>'estimated_minutes')::integer>=240 AND (r->>'review_required')::boolean, 'unspecified freezing needs an explicit assumption';
    r := pg_temp.lg_kini_recipe_elapsed_v2('굽기','후식','[{"설명":"180~200℃ 오븐에서 4등분한 재료를 굽는다."}]');
    ASSERT (r->>'step_total_minutes')::numeric=0, 'temperature and cutting count are not durations';
    r := pg_temp.lg_kini_recipe_elapsed_v2('기타','반찬','[{"설명":"3일 동안 숙성한다."}]');
    ASSERT (r->>'step_total_minutes')::numeric=4320, 'multi-day wait must be preserved';
    r := pg_temp.lg_kini_recipe_elapsed_v2('기타','반찬','[{"설명":"하룻밤 불린다."}]');
    ASSERT (r->>'step_total_minutes')::numeric=480, 'overnight conversion';
    ASSERT pg_temp.lg_kini_recipe_elapsed_v2('기타','반찬','[]') IS NULL, 'empty steps must remain unknown';
END;
$test$;

DO $catalog$
DECLARE sample_id text; original_time integer;
BEGIN
    ASSERT NOT EXISTS (SELECT 1 FROM public.recipes WHERE total_cook_time_minutes IS NULL OR total_cook_time_minutes<=0), 'recipe time coverage';
    ASSERT NOT EXISTS (SELECT 1 FROM public.recipes WHERE total_cook_time_minutes IS DISTINCT FROM coalesce(cook_time_minutes,estimated_cook_time_minutes)), 'generated total precedence';
    ASSERT NOT EXISTS (SELECT 1 FROM public.recipes WHERE cook_time_minutes IS NULL AND cook_time_estimate_version='lg_kini_elapsed_v2'
        AND ((cooking->>'조리시간_분')::integer IS DISTINCT FROM estimated_cook_time_minutes OR cook_time_status<>'추정')), 'JSON/column consistency';
    SELECT id,cook_time_minutes INTO sample_id,original_time FROM public.recipes ORDER BY id LIMIT 1;
    UPDATE public.recipes SET cook_time_minutes=7 WHERE id=sample_id;
    ASSERT (SELECT total_cook_time_minutes=7 FROM public.recipes WHERE id=sample_id), 'verified total takes precedence';
    UPDATE public.recipes SET cook_time_minutes=original_time WHERE id=sample_id;
END;
$catalog$;
