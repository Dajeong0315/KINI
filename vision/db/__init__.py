"""LG_KINI 고내 재고 DB 연동 (kini_private 재고 원장: inventory_items + inventory_events).
설명: docs/02_기술문서/90_Vision_모듈_참조.md 6장.

- pg_client.py      : Postgres 직접 연결 (psycopg 3). reader(읽기 전용) / writer(쓰기)
- repository.py     : 인식 결과 → 변경 후보(읽기만), 확인된 변경만 apply_inventory_event 로 원장에 확정,
                      특이사항 수정, 현재 재고·이 촬영의 원장 항목 조회
- ingredient_map.py : 인식 품목(item_id) → public.ingredients.id 매핑 (자동 등록 없음)
- supabase_client.py: 사진 Storage 업로드 전용 (UPLOAD_PHOTOS=true 일 때만)

DB 에 쓰는 것은 inventory_items INSERT(입고 lot, 수량 0), select kini_private.apply_inventory_event(...)
(source='vision', 확정 이벤트), inventory_items.user_note UPDATE 3가지뿐입니다.
lot 잔량은 DB 트리거가 바꾸며, 이 코드는 잔량을 직접 고치거나 원장을 UPDATE·DELETE 하지 않습니다.
"""
