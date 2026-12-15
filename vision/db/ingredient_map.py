"""인식 품목(item_id: 'milk', 'pkg_*', 'user_*') → public.ingredients.id ('ingredient:milk') 매핑.

순서
  ① ingredients.details->>'대표코드' = item_id
  ② ingredients.name = config.ITEMS[item_id]["name"] (없으면 결과에 들어 있던 표시 이름)
  ③ 못 찾으면 매핑 실패 → DB 에 쓰지 않음 (ingredients 에 자동 등록하지 않음)
같은 조건에 맞는 재료가 2개 이상이면 잘못 고를 수 있으므로 실패로 봄.

조회는 reader(읽기 전용 연결)로만. 결과는 메모리에 캐시하고, 로그에는 실패한 품목만 남김.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

import config

# 고정 SQL (파라미터 바인딩만)
SQL_BY_CODE = ("select id from public.ingredients "
               "where details->>%s = %s order by id limit 2")
SQL_BY_NAME = ("select id from public.ingredients "
               "where name = %s order by id limit 2")
READER_SQL = frozenset({SQL_BY_CODE, SQL_BY_NAME})

NOT_FOUND = "재료 목록에 없음"
AMBIGUOUS = "재료 목록에서 여러 개 일치"


@dataclass(frozen=True)
class Mapping:
    item_id: str
    ingredient_id: str | None
    how: str                       # 'code' | 'name' | NOT_FOUND | AMBIGUOUS
    name: str | None = None        # 매핑에 쓴(또는 시도한) 표시 이름

    @property
    def ok(self) -> bool:
        return self.ingredient_id is not None


def _id(row):
    """dict_row(저장소·점검 도구) 와 tuple 행 모두."""
    return row["id"] if isinstance(row, dict) else row[0]


def candidate_names(item_id: str, display_name: str | None = None) -> list[str]:
    """② 단계에서 찾을 이름: config.ITEMS 이름 → 결과의 표시 이름 (중복·빈 값 제외)."""
    item = config.ITEMS.get(item_id, {})
    names = [item.get("name"), display_name, item.get("food")]     # food: OCR 이름 안의 식품 단어 ('연세두유' → 두유)
    out = []
    for n in names:
        n = (n or "").strip()
        if n and n not in out:
            out.append(n)
    return out


class IngredientMapper:
    """run_read(fn): fn(cursor) 을 읽기 전용 트랜잭션에서 실행하는 함수 (Repository._read)."""

    def __init__(self, run_read: Callable, log: Callable[[str], None] = print) -> None:
        self.run_read = run_read
        self.log = log
        self.cache: dict[tuple[str, tuple[str, ...]], Mapping] = {}

    def resolve(self, item_id: str, display_name: str | None = None) -> Mapping:
        """DB 오류(연결 등)는 그대로 올림 (캐시하지 않음 → 다음에 다시 시도)."""
        names = tuple(candidate_names(item_id, display_name))
        key = (item_id, names)
        if key in self.cache:
            return self.cache[key]

        def lookup(cur):
            cur.execute(SQL_BY_CODE, (config.INGREDIENT_CODE_KEY, item_id))
            rows = cur.fetchall()
            if len(rows) == 1:
                return Mapping(item_id, _id(rows[0]), "code", names[0] if names else None)
            if len(rows) > 1:
                return Mapping(item_id, None, AMBIGUOUS, names[0] if names else None)
            for n in names:
                cur.execute(SQL_BY_NAME, (n,))
                rows = cur.fetchall()
                if len(rows) == 1:
                    return Mapping(item_id, _id(rows[0]), "name", n)
                if len(rows) > 1:
                    return Mapping(item_id, None, AMBIGUOUS, n)
            return Mapping(item_id, None, NOT_FOUND, names[0] if names else None)

        m = self.run_read(lookup)
        self.cache[key] = m
        if not m.ok:
            self.log(f"DB: 재료 매핑 실패 — {m.name or item_id}({item_id}): {m.how} "
                     f"(public.ingredients 에 '{config.INGREDIENT_CODE_KEY}'={item_id} 또는 같은 이름이 없음)")
        return m
