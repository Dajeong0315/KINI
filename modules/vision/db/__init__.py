"""LG_KINI 고내 재고 DB 연동 (kini_private 스키마, 기준: supabase/lg_kini_fridge_vision.sql,
설명: docs/DB_재고테이블_설계_설명.md).

- pg_client.py      : Postgres 직접 연결 (psycopg 3). reader(읽기 전용) / writer(쓰기)
- repository.py     : 변경 후보(stock_event) 저장, 확인·거절(함수), 특이사항 수정, 현재 재고·대기 이벤트 조회
- ingredient_map.py : 인식 품목(item_id) → public.ingredients.id 매핑 (자동 등록 없음)
- supabase_client.py: 사진 Storage 업로드 전용 (UPLOAD_PHOTOS=true 일 때만)

DB 에 쓰는 것은 stock_event INSERT, fridge_stock.user_note UPDATE, confirm/reject 함수 호출 4가지뿐입니다.
재고(fridge_stock)는 직접 INSERT·DELETE 하지 않습니다.
"""
