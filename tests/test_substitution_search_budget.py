import sqlite3

import pytest

from app.services.substitution_search import SearchUnavailable, reserve_search


def test_public_cache_delete_preserves_usage_ledger(tmp_path,monkeypatch):
    from app.services.substitution_search import PublicEvidenceCache
    path=tmp_path/'public-and-budget.sqlite3'
    monkeypatch.setenv('KINI_TAVILY_BUDGET_FILE',str(path))
    monkeypatch.setenv('KINI_TAVILY_BUDGET_MODE','unlimited')
    reserve_search()
    cache=PublicEvidenceCache();cache.set('public-example',b'{"public":true}',60)
    cache.delete('public-example');assert cache.get('public-example') is None
    with sqlite3.connect(path) as db:assert db.execute('SELECT calls FROM budget').fetchone()[0]==1


def test_search_unlimited_keeps_usage_and_can_restore_limit(tmp_path, monkeypatch):
    path = tmp_path / 'search.sqlite3'
    monkeypatch.setenv('KINI_TAVILY_BUDGET_FILE', str(path))
    monkeypatch.setenv('KINI_TAVILY_MAX_CALLS', '1')
    monkeypatch.setenv('KINI_TAVILY_MAX_USD', '0.008')
    reserve_search()
    with pytest.raises(SearchUnavailable):
        reserve_search()
    monkeypatch.setenv('KINI_TAVILY_BUDGET_MODE', 'unlimited')
    for _ in range(6):
        reserve_search()
    with sqlite3.connect(path) as db:
        calls, used = db.execute('SELECT calls,reserved_usd FROM budget').fetchone()
    assert calls == 7 and used == '0.056'
    monkeypatch.setenv('KINI_TAVILY_BUDGET_MODE', 'limited')
    with pytest.raises(SearchUnavailable):
        reserve_search()


def test_invalid_search_budget_mode_fails_closed(tmp_path, monkeypatch):
    monkeypatch.setenv('KINI_TAVILY_BUDGET_FILE', str(tmp_path / 'search.sqlite3'))
    monkeypatch.setenv('KINI_TAVILY_BUDGET_MODE', 'typo')
    with pytest.raises(SearchUnavailable):
        reserve_search()
