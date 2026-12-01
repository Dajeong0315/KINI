"""Offline checks for the deployed public-food evidence search boundary."""
import json
import sqlite3

import pytest
import requests

from app.services.substitution_search import (
    SearchUnavailable, TavilyPublicFoodSearch, approved_url, reserve_search,
)


@pytest.fixture
def search_budget(tmp_path, monkeypatch):
    path = tmp_path / 'search-budget.sqlite3'
    monkeypatch.setenv('KINI_TAVILY_BUDGET_FILE', str(path))
    monkeypatch.setenv('KINI_TAVILY_MAX_CALLS', '1')
    monkeypatch.setenv('KINI_TAVILY_MAX_USD', '0.008')
    monkeypatch.setenv('KINI_TAVILY_BUDGET_MODE', 'limited')
    monkeypatch.setenv('TAVILY_API_KEY', 'synthetic-key-only')
    return path


def test_unlimited_search_keeps_usage_and_can_restore_limit(search_budget, monkeypatch):
    reserve_search()
    with pytest.raises(SearchUnavailable, match='search_budget_exhausted'):
        reserve_search()
    monkeypatch.setenv('KINI_TAVILY_BUDGET_MODE', 'unlimited')
    for _ in range(6):
        reserve_search()
    with sqlite3.connect(search_budget) as db:
        assert db.execute('SELECT calls,reserved_usd FROM budget').fetchone() == (7, '0.056')
    monkeypatch.setenv('KINI_TAVILY_BUDGET_MODE', 'limited')
    with pytest.raises(SearchUnavailable):
        reserve_search()


def test_invalid_mode_blocks_search_before_network(search_budget, monkeypatch):
    monkeypatch.setenv('KINI_TAVILY_BUDGET_MODE', 'typo')
    monkeypatch.setattr(requests, 'Session', lambda: pytest.fail('unexpected network'))
    with pytest.raises(SearchUnavailable, match='search_budget_unavailable'):
        TavilyPublicFoodSearch().search('두부')


@pytest.mark.parametrize('url', [
    'http://mfds.go.kr/item', 'https://mfds.go.kr.evil.example/item',
    'https://user:password@mfds.go.kr/item', 'https://mfds.go.kr:444/item', None,
])
def test_source_urls_reject_unapproved_destinations(url):
    assert not approved_url(url)


@pytest.mark.parametrize('value', ['', 'x' * 101, 'test@example.com', {'profile': 'private'}, None])
def test_invalid_input_never_reaches_network(search_budget, monkeypatch, value):
    monkeypatch.setattr(requests, 'Session', lambda: pytest.fail('unexpected network'))
    with pytest.raises(SearchUnavailable, match='invalid_public_food'):
        TavilyPublicFoodSearch().search(value)
    assert not search_budget.exists()


def fake_transport(monkeypatch, body=None, *, failure=None):
    calls = []

    class Session:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def post(self, url, **kwargs):
            assert self.trust_env is False
            assert url == 'https://api.tavily.com/search'
            assert kwargs['timeout'] == (2, 10) and kwargs['allow_redirects'] is False
            assert kwargs['json']['query'] == '두부 식재료 대체 영양 성분'
            assert kwargs['json']['include_answer'] is False
            assert kwargs['json']['include_raw_content'] is False
            calls.append(kwargs)
            if failure:
                raise failure
            return Response()

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def raise_for_status(self):
            pass

        def iter_content(self, _):
            yield body

    monkeypatch.setattr(requests, 'Session', Session)
    return calls


def test_search_filters_sources_and_never_claims_substitution_clearance(search_budget, monkeypatch):
    body = json.dumps({'results': [
        {'url': 'https://mfds.go.kr/item', 'title': 't' * 250, 'content': 'c' * 2100},
        {'url': 'https://invalid.example/item', 'title': 'bad', 'content': 'untrusted'},
        {'url': 'https://fdc.nal.usda.gov/item', 'title': 'USDA', 'content': 'public food facts'},
    ]}).encode()
    calls = fake_transport(monkeypatch, body)
    result = TavilyPublicFoodSearch().search('두부')
    assert len(calls) == 1 and len(result['sources']) == 2
    assert len(result['sources'][0]['title']) == 200 and len(result['sources'][0]['snippet']) == 2000
    assert result['status'] == 'evidence_only' and result['allergy_clearance'] is False
    assert result['nutrition_equivalence'] == 'not_verified'


@pytest.mark.parametrize('body', [b'not-json', b'[]', b'{}', b'x' * 131073],
                         ids=['invalid-json', 'array', 'missing-results', 'oversize'])
def test_bad_upstream_response_is_controlled_and_consumes_one_attempt(search_budget, monkeypatch, body):
    calls = fake_transport(monkeypatch, body)
    with pytest.raises(SearchUnavailable, match='search_failed'):
        TavilyPublicFoodSearch().search('두부')
    assert len(calls) == 1
    with sqlite3.connect(search_budget) as db:
        assert db.execute('SELECT calls FROM budget').fetchone()[0] == 1


def test_timeout_has_no_retry_or_unsanitized_error(search_budget, monkeypatch):
    calls = fake_transport(monkeypatch, failure=requests.Timeout('private upstream details'))
    with pytest.raises(SearchUnavailable, match='^search_failed$'):
        TavilyPublicFoodSearch().search('두부')
    assert len(calls) == 1
