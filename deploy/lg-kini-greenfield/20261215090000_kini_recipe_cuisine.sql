-- Add an independently indexed cuisine classification. `category` remains the
-- meal/use category and JSONB source payloads are not duplicated.
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '60s';

ALTER TABLE public.recipes
    ADD COLUMN IF NOT EXISTS cuisine text;

ALTER TABLE public.recipes
    DROP CONSTRAINT IF EXISTS recipes_cuisine_check;
ALTER TABLE public.recipes
    ADD CONSTRAINT recipes_cuisine_check
    CHECK (cuisine IS NULL OR cuisine IN ('korean','western','chinese','japanese','other'));

-- Only explicit lexical evidence is assigned to a foreign cuisine. Remaining
-- records are kept as `other` until a reviewed classification is available;
-- this avoids silently claiming that every public recipe is Korean.
UPDATE public.recipes
SET cuisine = CASE
    WHEN name ~* '(파스타|스파게티|리조또|피자|스테이크|그라탱|샐러드|수프|케이크|쿠키|머핀|타르트|초콜릿|브레드|샌드위치|햄버거)' THEN 'western'
    WHEN name ~* '(중식|중국식|짜장|자장|짬뽕|탕수|마파|깐풍|깐쇼|유린기|양장피|팔보채|고추잡채|동파육|멘보샤|라조기|어향)' THEN 'chinese'
    WHEN name ~* '(일식|일본식|초밥|스시|사시미|우동|소바|라멘|돈부리|규동|가츠동|오야코동|스키야키|오코노미야키|타코야키|야키소바|오차즈케|차완무시)' THEN 'japanese'
    WHEN category IN ('디저트','과자','빵','차/음료/술','양념/소스/잼') THEN 'other'
    WHEN category IN ('밑반찬','메인반찬','국/탕','찌개','밥/죽/떡','김치/젓갈/장류')
         OR name ~* '(한식|한국식|김치|불고기|비빔밥|된장|고추장|잡채|전골|국밥|나물|갈비|김밥|떡볶이|삼계탕)' THEN 'korean'
    ELSE COALESCE(cuisine, 'other')
END
WHERE cuisine IS NULL;

CREATE INDEX IF NOT EXISTS recipes_release_cuisine_idx
    ON public.recipes (release_id, cuisine, id);

COMMENT ON COLUMN public.recipes.cuisine IS
    'Reviewed/lexically classified cuisine family: Korean, Western, Chinese, Japanese, or other. NULL is reserved for future unclassified inserts; migrated unknown rows use other.';
COMMIT;
