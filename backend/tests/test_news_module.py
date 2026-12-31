"""Synthetic inputs only; no live sites, company records or private files."""

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from app.contracts.companies import CompanyProfile
from app.contracts.news import NewsItem, RankedNews
from app.modules.news.mapping import extract_topics
from app.modules.news.ranking import date_warnings, rank_news, rank_one
from app.modules.news.service import adapt_unique, to_news_item
from app.modules.news.url_import import ForbiddenURL, fetch_public, import_url, validate_target

AS_OF = datetime(2026, 10, 21, 0, tzinfo=timezone.utc)
FIXTURES = Path(__file__).resolve().parents[2] / 'data/fixtures/contracts/v0.2'


def company(loan=True, code='47.71'):
    raw = json.loads((FIXTURES / 'company-full.json').read_text(encoding='utf-8'))
    raw['product_flags']['loa'] = loan
    raw['okved_code'] = code
    return CompanyProfile.model_validate(raw)


def item(**changes):
    raw = dict(title='Тест: ключевая ставка', url='https://example.org/test',
               source='Synthetic', summary='<p>Искусственное описание</p>',
               published_at=(AS_OF - timedelta(days=1)).isoformat(),
               fetched_at=(AS_OF - timedelta(hours=1)).isoformat())
    raw.update(changes)
    return to_news_item(raw)


def test_adapter_exact_public_contract_and_stable_identity():
    news = item()
    assert set(news.model_dump()) == set(NewsItem.model_fields)
    assert news.body_text == ''
    assert news.summary == 'Искусственное описание'
    assert news.topics == ['interest_rates']
    assert item(title='Исправленный заголовок').news_id == news.news_id
    assert NewsItem.model_validate_json(news.model_dump_json()) == news


def test_unknown_fields_not_invented():
    news = item(summary='', source='', published_at='broken')
    assert (news.summary, news.source_name, news.published_at) == (None, None, None)
    with pytest.raises(ValueError):
        item(fetched_at='not a date')


def test_normalized_fingerprint_and_duplicate_content():
    first = item(title='  ТЕСТ  Новости ', summary='Описание')
    other = item(title='тест новости', summary='описание', url='https://example.org/other')
    assert first.content_fingerprint == other.content_fingerprint
    raw = dict(title='Тест', summary='Описание', url='https://example.org/1', fetched_at=AS_OF.isoformat())
    assert len(adapt_unique([raw, raw, dict(raw, url='https://example.org/2')])) == 1


@pytest.mark.parametrize('loan,points', [(True, 7), (False, 4), (None, 4)])
def test_exact_product_role_and_freshness(loan, points):
    ranked = rank_one(item(), company(loan), 'cfo', AS_OF)
    assert ranked.rank_score == points
    assert ranked.rank_score == sum(r.points for r in ranked.relevance_reasons)
    assert all(r.source_ref for r in ranked.relevance_reasons)
    assert RankedNews.model_validate_json(ranked.model_dump_json()) == ranked


@pytest.mark.parametrize('days,points', [(0, 2), (7, 2), (7.001, 1), (30, 1), (30.001, 0), (-1, 0)])
def test_freshness_boundaries(days, points):
    ranked = rank_one(item(title='Тест', published_at=(AS_OF - timedelta(days=days)).isoformat()),
                      company(False), 'ceo', AS_OF)
    assert ranked.rank_score == points


@pytest.mark.parametrize('role', ['ceo', 'cfo'])
@pytest.mark.parametrize('days,freshness', [(1, 2), (8, 1)])
def test_readable_explanations_preserve_features_points_refs_and_order(role, days, freshness):
    news = item(title='Синтетический тест: строительство, кредитование, регулирование',
                published_at=(AS_OF - timedelta(days=days)).isoformat())
    profile = company(True, '42.99')
    row = rank_one(news, profile, role, AS_OF)
    assert [(reason.feature, reason.points, reason.source_ref) for reason in row.relevance_reasons] == [
        ('industry_match', 4, f'company:{profile.company_id}:MAINOKVED_CODE'),
        ('product_match', 3, f'company:{profile.company_id}:CL_PRODUCT_LOA_MARK'),
        ('role_priority', 2, f'news:{news.news_id}'),
        ('freshness', freshness, f'news:{news.news_id}'),
    ]
    assert (row.rank_score, row.relevance_level, row.ranking_version) == (9 + freshness, 'high', 'ranker_v1')
    for reason in row.relevance_reasons:
        assert not any(term in reason.explanation.lower() for term in
                       ('ranker_v1', 'ranking_as_of', 'true', 'словар', 'флаг', 'оквэд', 'ceo', 'cfo'))
    other = item(title='Тест без тематических совпадений', url='https://example.org/low')
    assert [ranked.news.news_id for ranked in rank_news([other, news], profile, role, AS_OF)] == [news.news_id, other.news_id]


def test_future_and_missing_dates_flagged_not_fresh():
    future = item(published_at=(AS_OF + timedelta(seconds=1)).isoformat())
    missing = item(published_at=None)
    assert date_warnings(future, AS_OF) == ['future_publication_date']
    assert date_warnings(missing, AS_OF) == ['missing_or_invalid_publication_date']
    for news in [future, missing]:
        assert 'freshness' not in [r.feature for r in rank_one(news, company(), 'cfo', AS_OF).relevance_reasons]


def test_okved_match_is_code_prefix_not_substring():
    news = item(title='Синтетическая новость: строительство')
    assert rank_one(news, company(code='42.99'), 'ceo', AS_OF).rank_score == 6
    assert rank_one(news, company(code='420'), 'ceo', AS_OF).rank_score == 2
    assert rank_one(news, company(code=None), 'ceo', AS_OF).rank_score == 2


@pytest.mark.parametrize('title,loan,level,score', [
    ('Тест', False, 'low', 2),
    ('Ключевая ставка', True, 'medium', 5),
    ('Строительство', False, 'high', 6),
])
def test_thresholds(title, loan, level, score):
    result = rank_one(item(title=title), company(loan, '42.99'), 'ceo', AS_OF)
    assert (result.relevance_level, result.rank_score) == (level, score)


def test_medium_lower_threshold_and_low_upper_boundary():
    news = item(title='Ключевая ставка', published_at=None)
    assert rank_one(news, company(True), 'ceo', AS_OF).rank_score == 3
    assert rank_one(news, company(False), 'cfo', AS_OF).rank_score == 2


def test_no_fabricated_region_or_counterparty():
    news = item(title='Москва U_10101 кредитование')
    features = {r.feature for r in rank_one(news, company(), 'ceo', AS_OF).relevance_reasons}
    assert not features & {'counterparty_match', 'region_match'}


def test_total_sort_snapshot_and_repeatability():
    a = item(title='Тест', url='https://example.org/a')
    b = item(title='Тест', url='https://example.org/b')
    missing = item(title='Тест', url='https://example.org/null', published_at=None)
    future = item(title='Тест', url='https://example.org/future',
                  published_at=(AS_OF + timedelta(days=1)).isoformat())
    after = item(url='https://example.org/after', fetched_at=(AS_OF + timedelta(seconds=1)).isoformat())
    inputs = [a, b, missing, future, after]
    result = rank_news(inputs, company(False), 'ceo', AS_OF)
    assert len(result) == 4
    assert [r.news.news_id for r in result[:2]] == sorted([a.news_id, b.news_id])
    assert result == rank_news(list(reversed(inputs)), company(False), 'ceo', AS_OF)
    assert [r.model_dump_json() for r in result] == [r.model_dump_json() for r in rank_news(inputs, company(False), 'ceo', AS_OF)]
    with pytest.raises(ValueError):
        rank_news([a, a], company(), 'cfo', AS_OF)
    with pytest.raises(ValueError):
        rank_one(a, company(), 'admin', AS_OF)
    with pytest.raises(ValueError):
        rank_one(a, company(), 'cfo', AS_OF.replace(tzinfo=None))


def test_versioned_dictionary_is_deterministic():
    assert extract_topics('Ключевая ставка, кредитование и ликвидность') == ['credit_conditions', 'interest_rates', 'liquidity']
    assert extract_topics('Спортивное событие') == []


def dns(*ips):
    return lambda *args, **kwargs: [(2, 1, 6, '', (ip, 443)) for ip in ips]


@pytest.mark.parametrize('url', ['file:///etc/passwd', 'http://cbr.ru/press/',
    'https://localhost/', 'https://cbr.ru.evil.example/', 'https://user:pass@cbr.ru/',
    'https://cbr.ru:444/', 'https://127.0.0.1/'])
def test_forbidden_url(url):
    with pytest.raises(ForbiddenURL):
        validate_target(url, {'cbr.ru'}, dns('8.8.8.8'))


@pytest.mark.parametrize('ip', ['127.0.0.1', '10.0.0.1', '169.254.169.254', '::1',
                               'fd00::1', '::ffff:127.0.0.1', '224.0.0.1'])
def test_all_dns_answers_must_be_public(ip):
    with pytest.raises(ForbiddenURL):
        validate_target('https://cbr.ru/', {'cbr.ru'}, dns('8.8.8.8', ip))


class Response:
    def __init__(self, status=200, headers=None, data=b'<html/>'):
        self.status, self.headers, self.data = status, headers or {}, data

    def getheader(self, key, default=None):
        return self.headers.get(key, default)

    def read1(self, size):
        chunk, self.data = self.data[:size], self.data[size:]
        return chunk


def transport(responses):
    calls = []

    class Connection:
        sock = None

        def __init__(self, host, ip, timeout):
            calls.append((host, ip))

        def request(self, *args, **kwargs):
            pass

        def getresponse(self):
            return responses.pop(0)

        def close(self):
            pass

    return Connection, calls


def test_dns_pinned_and_redirect_checked_before_connection():
    factory, calls = transport([Response(302, {'Location': 'https://127.0.0.1/admin'})])
    with pytest.raises(ForbiddenURL):
        fetch_public('https://cbr.ru/', {'cbr.ru'}, resolver=dns('8.8.8.8'), connection_factory=factory)
    assert calls == [('cbr.ru', '8.8.8.8')]


@pytest.mark.parametrize('response', [Response(data=b'x' * 11),
    Response(headers={'Content-Length': '11'}), Response(status=403),
    Response(headers={'Content-Encoding': 'gzip'})])
def test_bounded_response_and_http_failure(response):
    factory, _ = transport([response])
    with pytest.raises((ValueError, OSError)):
        fetch_public('https://cbr.ru/', {'cbr.ru'}, max_bytes=10,
                     resolver=dns('8.8.8.8'), connection_factory=factory)


def test_html_import_no_script_no_invented_publication_date():
    html = '''<html><title>Синтетический тест</title><meta name="description" content="Искусственное описание">
    <article><p>Тестовый текст<script>secret()</script></p></article></html>'''.encode()
    news = import_url('https://cbr.ru/press/test', fetcher=lambda *args: (
        html, {'final_url': args[0], 'content_type': 'text/html; charset=utf-8'}))
    assert news.body_text == 'Тестовый текст'
    assert news.published_at is None
    assert news.source_name == 'Банк России'
    assert 'secret' not in news.body_text


def test_failed_extraction_is_error_not_stub():
    with pytest.raises(ValueError):
        import_url('https://cbr.ru/press/test', fetcher=lambda *args: (
            b'<html><title>Empty</title></html>',
            {'final_url': args[0], 'content_type': 'text/html'}))


def test_cbr_specific_container_excludes_navigation_and_uses_heading():
    html = '''<title>Site</title><nav>Menu</nav><h1>Синтетический релиз</h1>
    <div class="landing-text"><div><p>Первый абзац</p></div><p>Второй абзац</p></div>
    <footer>Footer</footer>'''.encode()
    news = import_url('https://cbr.ru/press/test', fetcher=lambda *args: (
        html, {'final_url': args[0], 'content_type': 'text/html'}))
    assert news.title == 'Синтетический релиз'
    assert news.body_text == 'Первый абзац Второй абзац'


def test_generic_metadata_is_not_an_article():
    with pytest.raises(ValueError):
        import_url('https://cbr.ru/press/test', fetcher=lambda *args: (
            b'<title>Site</title><meta name="description" content="Category name">',
            {'final_url': args[0], 'content_type': 'text/html'}))


@pytest.mark.parametrize('container', [
    '<div class>', '<div class="">', '<div>',
    '<div class="other">', '<div class="landing-text">',
    '<div class="landing-text"><div class>',
])
def test_article_import_handles_missing_empty_and_valueless_class(container):
    html = ('<title>Synthetic</title><article>' + container +
            '<p>Synthetic body</p></div></article>').encode()
    news = import_url('https://cbr.ru/press/synthetic', fetcher=lambda url, hosts: (
        html, {'final_url': url, 'content_type': 'text/html'}))
    assert news.title == 'Synthetic'
    assert news.body_text == 'Synthetic body'


def test_valueless_class_without_article_content_still_fails_extraction():
    with pytest.raises(ValueError, match='No substantive article body'):
        import_url('https://cbr.ru/press/synthetic', fetcher=lambda url, hosts: (
            b'<title>Synthetic</title><div class><p>Synthetic body</p></div>',
            {'final_url': url, 'content_type': 'text/html'}))
