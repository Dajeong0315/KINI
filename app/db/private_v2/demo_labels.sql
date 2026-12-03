-- Add visible provenance to the same eight tables; no additional tables/views.
SET LOCAL search_path=kini_private,pg_catalog;
DO $labels$
DECLARE t text;
BEGIN
 FOREACH t IN ARRAY ARRAY['accounts','members','inventory_items','inventory_events','recommendations','cooking_sessions','meals','operation_logs'] LOOP
  EXECUTE format('ALTER TABLE kini_private.%I ADD COLUMN data_label text NOT NULL DEFAULT %L CHECK(data_label IN (%L,%L))',
   t,'일반자료','일반자료','가짜·시연용');
  EXECUTE format('COMMENT ON COLUMN kini_private.%I.data_label IS %L',t,
   '자료구분: 가짜·시연용은 설명을 위해 만든 예시입니다. 일반자료는 이번 예시 외 자료이며 실제 사용자 검증을 뜻하지 않습니다.');
 END LOOP;
END;
$labels$;

CREATE FUNCTION kini_private.validate_demo_scope() RETURNS trigger
LANGUAGE plpgsql SET search_path=kini_private,pg_catalog AS $$
DECLARE label text;
BEGIN
 IF TG_TABLE_NAME='accounts' THEN
  IF TG_OP='UPDATE' AND NEW.data_label<>OLD.data_label THEN
   RAISE EXCEPTION 'account_data_label_is_immutable' USING ERRCODE='23514';
  END IF;
 ELSE
  IF NEW.account_id IS NULL THEN
   IF NEW.data_label='가짜·시연용' THEN RAISE EXCEPTION 'demo_account_required' USING ERRCODE='23514'; END IF;
  ELSE
   SELECT data_label INTO label FROM accounts WHERE id=NEW.account_id FOR KEY SHARE;
   IF label IS DISTINCT FROM NEW.data_label THEN
    RAISE EXCEPTION 'demo_and_general_data_cannot_mix' USING ERRCODE='23514';
   END IF;
  END IF;
 END IF;
 RETURN NEW;
END;
$$;
REVOKE ALL ON FUNCTION kini_private.validate_demo_scope() FROM PUBLIC;
DO $guards$
DECLARE t text;
BEGIN
 FOREACH t IN ARRAY ARRAY['accounts','members','inventory_items','inventory_events','recommendations','cooking_sessions','meals','operation_logs'] LOOP
  EXECUTE format('CREATE TRIGGER demo_scope BEFORE INSERT OR UPDATE ON kini_private.%I FOR EACH ROW EXECUTE FUNCTION kini_private.validate_demo_scope()',t);
 END LOOP;
END;
$guards$;

COMMENT ON COLUMN kini_private.accounts.id IS '가정 계정의 내부 고유번호. 사람이 입력하는 로그인 아이디는 login_name입니다.';
COMMENT ON COLUMN kini_private.accounts.login_name IS '로그인 아이디. 예시 계정은 demo입니다.';
COMMENT ON COLUMN kini_private.accounts.password_hash IS '비밀번호 검증용 해시. 긴 문자열이 정상이며 비밀번호 원문을 저장하지 않습니다.';
COMMENT ON COLUMN kini_private.members.profile IS '키·몸무게·활동량 등 선택 프로필. 빈 객체는 미입력입니다.';
COMMENT ON COLUMN kini_private.inventory_items.weight_info IS '확인/추정/미확인 중량과 근거. 미확인 grams는 null입니다.';
COMMENT ON COLUMN kini_private.recommendations.conditions IS '누가 어떤 조건으로 메뉴 추천을 요청했는지 저장합니다.';
COMMENT ON COLUMN kini_private.recommendations.candidates IS '추천된 메뉴 목록. 공통 레시피의 출처·ID·버전을 연결합니다.';
COMMENT ON COLUMN kini_private.cooking_sessions.ingredients IS '이번 요리에 적용한 재료와 수량 목록입니다.';
COMMENT ON COLUMN kini_private.inventory_events.items IS '재고별 변경량과 변경 전후 수량입니다.';
COMMENT ON COLUMN kini_private.meals.items IS '먹은 메뉴·섭취량·영양정보. 미확인 영양은 null과 pending으로 표시합니다.';
COMMENT ON COLUMN kini_private.operation_logs.details IS '호출·오류·알림의 구조화 상세정보. 원문 대화와 인증정보는 보관하지 않습니다.';
