-- 20261210072407_kini_fridge_latest_photo 원복 (자동 실행 대상 아님, 명시적으로 실행).
-- 컬럼만 지운다. Storage 버킷 fridge-photos 와 그 안의 사진은 Storage 화면(또는 API)에서 먼저 비운 뒤 따로 지운다
-- (storage.objects 행을 SQL 로 지우면 실제 파일이 남음).
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '15s';

ALTER TABLE kini_private.fridges DROP COLUMN IF EXISTS latest_photo;

COMMIT;
