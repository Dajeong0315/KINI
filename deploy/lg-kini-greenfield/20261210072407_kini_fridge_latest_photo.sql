-- 원격 보기: 냉장고마다 '최근 문 닫힘 이후 내부 사진'(Vision 모듈이 분석한 원본 사진)의 위치를 둔다.
-- 사진 파일은 Storage 비공개 버킷 fridge-photos 에 두고(<fridge_id>/<capture_id>.jpg), 이 컬럼에는 위치만 적는다.
-- Vision(modules/vision/supabase_sync.py)이 문 닫힘 분석 때마다 갱신하고 이전 사진은 지운다.
-- 앱은 기존 kini_app 의 fridges 조회 권한·가구 정책으로 이 컬럼을 읽고, 서버에서 서명 URL 을 만들어 보여 준다.
-- 기존 행은 바꾸지 않는다(NULL = 아직 사진 없음). 원복: 20261210072407_kini_fridge_latest_photo_rollback.sql
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '15s';

ALTER TABLE kini_private.fridges
    ADD COLUMN latest_photo jsonb
    CONSTRAINT fridges_latest_photo_shape CHECK (
        latest_photo IS NULL OR (
            jsonb_typeof(latest_photo) = 'object'
            AND latest_photo ?& ARRAY['bucket', 'path', 'capture_id', 'captured_at']
        )
    );

COMMENT ON COLUMN kini_private.fridges.latest_photo IS
    'Latest interior photo after the door closed (Vision analysis). '
    '{bucket, path, capture_id, captured_at(UTC ISO)} in the private Storage bucket. NULL until the first capture.';

INSERT INTO storage.buckets (id, name, public, file_size_limit, allowed_mime_types)
VALUES ('fridge-photos', 'fridge-photos', false, 5242880, ARRAY['image/jpeg'])
ON CONFLICT (id) DO NOTHING;

COMMIT;
