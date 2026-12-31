"""NEWS-QA-01 gaps only: synthetic data, fake transports, no runtime storage."""

from datetime import datetime, timedelta, timezone
from itertools import permutations
from unittest.mock import Mock

import pytest

from app.contracts.companies import CompanyProfile
from app.contracts.news import NewsItem, RankedNews, RelevanceReason
from app.modules.news import collector, http_client
from app.modules.news.ranking import rank_news, rank_one
from app.modules.news.service import adapt_unique, to_news_item
from app.modules.news.url_import import import_url

AS_OF = datetime(2026, 10, 21, tzinfo=timezone.utc)
SOURCE = collector.Source("qa", "Synthetic QA", "https://example.org/rss", "Test")


def article(**changes):
    raw = dict(title="Synthetic QA", url="https://example.org/qa", source="Synthetic",
               fetched_at=AS_OF.isoformat(), published_at=None)
    raw.update(changes)
    return raw


def profile(contract_json, *, loan=None, code=None):
    raw = contract_json("company-full")
    raw["okved_code"] = code
    raw["product_flags"]["loa"] = loan
    return CompanyProfile.model_validate(raw)


@pytest.mark.parametrize("role", ["ceo", "cfo"])
@pytest.mark.parametrize("loan", [True, False, None])
@pytest.mark.parametrize("title,topic,priority,product", [
    ("Ключевая ставка", "interest_rates", "cfo", True),
    ("Условия кредитования", "credit_conditions", "cfo", True),
    ("Ликвидность", "liquidity", "cfo", False),
    ("Стратегия", "strategy", "ceo", False),
    ("Отраслевой прогноз", "sector_outlook", "ceo", False),
    ("Регулирование", "regulation", "ceo", False),
    ("Транспорт", "transport", None, False),
    ("Строительство", "construction", None, False),
    ("Розничная торговля", "retail", None, False),
])
def test_each_topic_role_and_loan_flag(contract_json, role, loan, title, topic,
                                      priority, product):
    news = to_news_item(article(title=title))
    assert news.topics == [topic]
    expected = {}
    if product and loan is True:
        expected["product_match"] = 3
    if role == priority:
        expected["role_priority"] = 2
    result = rank_one(news, profile(contract_json, loan=loan), role, AS_OF)
    assert {r.feature: r.points for r in result.relevance_reasons} == expected
    assert result.rank_score == sum(expected.values())
    assert result.ranking_version == "ranker_v1"


@pytest.mark.parametrize("title,code,expected", [
    ("Транспорт", "49", 4), ("Транспорт", "50.10", 4),
    ("Транспорт", "51.21", 4), ("Транспорт", "149.1", 0),
    ("Строительство", "41.20", 4), ("Строительство", "42", 4),
    ("Строительство", "43.99", 4), ("Строительство", "43x", 0),
    ("Розничная торговля", "47", 4), ("Розничная торговля", "47.71", 4),
    ("Розничная торговля", "147", 0), ("Розничная торговля", "49.41", 0),
    ("Транспорт", "", 0), ("Транспорт", "unknown", 0),
])
def test_remaining_okved_groups_and_false_matches(contract_json, title, code, expected):
    result = rank_one(to_news_item(article(title=title)),
                      profile(contract_json, code=code), "ceo", AS_OF)
    assert result.rank_score == expected
    assert [r.feature for r in result.relevance_reasons] == (["industry_match"] if expected else [])


def test_multiple_matching_topics_award_each_feature_once_with_exact_evidence(contract_json):
    news = to_news_item(article(
        title="Транспорт, строительство, ключевая ставка, условия кредитования и ликвидность",
        published_at=(AS_OF - timedelta(days=2)).isoformat()))
    company = profile(contract_json, loan=True, code="49.41")
    result = rank_one(news, company, "cfo", AS_OF)
    expected = {
        "industry_match": (4, f"company:{company.company_id}:MAINOKVED_CODE"),
        "product_match": (3, f"company:{company.company_id}:CL_PRODUCT_LOA_MARK"),
        "role_priority": (2, f"news:{news.news_id}"),
        "freshness": (2, f"news:{news.news_id}"),
    }
    assert len(result.relevance_reasons) == len(expected)
    assert {r.feature: (r.points, r.source_ref) for r in result.relevance_reasons} == expected
    assert all(isinstance(r, RelevanceReason) and r.explanation.strip()
               for r in result.relevance_reasons)
    assert "финансового директора" in next(r.explanation for r in result.relevance_reasons if r.feature == "role_priority")
    assert (result.rank_score, result.relevance_level) == (11, "high")
    assert RankedNews.model_validate_json(result.model_dump_json()) == result


@pytest.mark.parametrize("topics", [[], ["unknown_topic"]])
def test_unknown_features_do_not_infer_points_from_names_or_other_products(contract_json, topics):
    raw = contract_json("company-full")
    raw["okved_code"] = None
    raw["product_flags"] = {key: True for key in raw["product_flags"]}
    raw["product_flags"]["loa"] = None
    news = to_news_item(article(title="Тестовый регион U_DEMO_001"))
    news = NewsItem.model_validate(dict(news.model_dump(), topics=topics))
    for role in ("ceo", "cfo"):
        result = rank_one(news, CompanyProfile.model_validate(raw), role, AS_OF)
        assert result.rank_score == 0
        assert result.relevance_reasons == []


def test_other_products_do_not_substitute_for_loan(contract_json):
    raw = contract_json("company-full")
    raw["product_flags"] = {key: True for key in raw["product_flags"]}
    raw["product_flags"]["loa"] = False
    result = rank_one(to_news_item(article(title="Ключевая ставка")),
                      CompanyProfile.model_validate(raw), "ceo", AS_OF)
    assert result.rank_score == 0


def test_all_sort_keys_and_null_future_dates_under_input_permutations(contract_json):
    def news(path, published=None, fetched=AS_OF, title="Synthetic QA"):
        return to_news_item(article(url=f"https://example.org/{path}", title=title,
                                   published_at=published, fetched_at=fetched.isoformat()))

    high = news("high", title="Ликвидность")  # Score precedes publication date.
    recent = news("recent", (AS_OF - timedelta(days=31)).isoformat())
    old = news("old", (AS_OF - timedelta(days=32)).isoformat())
    future = news("future", (AS_OF + timedelta(days=1)).isoformat())
    missing = news("missing", fetched=AS_OF - timedelta(hours=1))
    tie = news("tie", fetched=AS_OF - timedelta(hours=1))
    inputs = [high, recent, old, future, missing, tie]
    last = sorted([missing.news_id, tie.news_id])
    expected = [high.news_id, recent.news_id, old.news_id, future.news_id, *last]
    company = profile(contract_json)
    for order in permutations(inputs):
        assert [r.news.news_id for r in rank_news(order, company, "cfo", AS_OF)] == expected


def test_snapshot_boundary_timezone_equivalence_and_later_snapshot(contract_json):
    news = to_news_item(article(published_at=(AS_OF - timedelta(days=7)).isoformat()))
    later = to_news_item(article(url="https://example.org/later",
                                fetched_at=(AS_OF + timedelta(seconds=1)).isoformat()))
    company = profile(contract_json)
    first = rank_news([news, later], company, "ceo", AS_OF)
    assert [r.news.news_id for r in first] == [news.news_id]
    assert first[0].rank_score == 2
    assert first == rank_news([news, later], company, "ceo",
                              AS_OF.astimezone(timezone(timedelta(hours=3))))
    with pytest.raises(ValueError, match="after the ranking snapshot"):
        rank_one(later, company, "ceo", AS_OF)
    next_page_snapshot = rank_news([news, later], company, "ceo", AS_OF + timedelta(seconds=1))
    assert next_page_snapshot[0].rank_score == 1
    assert len(next_page_snapshot) == 2
    assert rank_news([news, later], company, "ceo", AS_OF) == first


def test_rss_to_dto_preserves_query_dates_and_first_accepted_item():
    feed = b'''<rss><channel><item><title>Synthetic QA</title>
    <link>/article?id=1#top</link><pubDate>Tue, 20 Oct 2026 12:00:00 +0300</pubDate>
    <description>&lt;p&gt;Summary&lt;/p&gt;</description></item></channel></rss>'''
    articles, count, skipped = collector.parse_feed(feed, SOURCE, "2026-10-21T03:00:00+03:00")
    first = to_news_item(articles[0])
    assert (count, skipped) == (1, 0)
    assert first.source_url == "https://example.org/article?id=1"
    assert first.published_at == datetime(2026, 10, 20, 9, tzinfo=timezone.utc)
    assert first.fetched_at == AS_OF
    assert (first.summary, first.body_text) == ("Summary", "")
    changed = dict(articles[0], title="Стратегия", fetched_at="2026-10-22T00:00:00Z")
    assert adapt_unique([articles[0], changed]) == [first]
    other_query = to_news_item(dict(articles[0], url="/article?id=2"))
    assert other_query.news_id != first.news_id
    assert other_query.content_fingerprint == first.content_fingerprint


def test_body_precedes_summary_for_fingerprint_and_topics():
    news = to_news_item(article(title="Synthetic", body_text="<p>Стратегия</p>", summary="Ключевая ставка"))
    same_body = to_news_item(article(title="Synthetic", body_text="СТРАТЕГИЯ", summary="Другое описание"))
    assert news.topics == ["strategy"]
    assert news.content_fingerprint == same_body.content_fingerprint
    assert news.summary == "Ключевая ставка"


def test_adapter_invalid_member_is_error_not_silent_partial_success():
    with pytest.raises(ValueError, match="title"):
        adapt_unique([article(), article(title="<p> </p>")])
    with pytest.raises(KeyError, match="url"):
        to_news_item({"title": "Synthetic"})


@pytest.mark.parametrize("status,attempts", [(404, 1), (500, 2)])
def test_rss_http_retry_policy_and_original_error(monkeypatch, status, attempts):
    error = http_client.SourceHTTPError(status)
    opener = Mock(side_effect=error)
    sleep = Mock()
    monkeypatch.setattr(http_client, "fetch_public", opener)
    monkeypatch.setattr(collector.time, "sleep", sleep)
    with pytest.raises(http_client.SourceHTTPError) as caught:
        collector.fetch_feed(collector.SOURCES["cbr"])
    assert caught.value is error
    assert opener.call_count == attempts
    assert sleep.call_count == attempts - 1


def test_rss_timeout_retries_once_and_partial_refresh_survives(monkeypatch, tmp_path):
    opener = Mock(side_effect=TimeoutError("Synthetic timeout"))
    monkeypatch.setattr(http_client, "fetch_public", opener)
    monkeypatch.setattr(collector.time, "sleep", Mock())
    with pytest.raises(TimeoutError):
        collector.fetch_feed(collector.SOURCES["cbr"])
    assert opener.call_count == 2

    good = collector.Source("good", "Synthetic good", "https://example.org/good", "Test")

    def fetch(source):
        if source == SOURCE:
            raise TimeoutError("Synthetic timeout")
        return b"<rss><channel/></rss>", {"http_status": 200}

    conn = collector.open_database(tmp_path / "prototype.sqlite")
    try:
        results = collector.collect([SOURCE, good], conn, fetch)
    finally:
        conn.close()
    assert [r["status"] for r in results] == ["error", "empty"]
    assert results[0]["error_type"] == "TimeoutError"


@pytest.mark.parametrize("failure", [404, 500, "timeout", "truncated"])
def test_article_transport_failures_close_connection_without_fallback(failure):
    closed = []

    class Response:
        status = failure if isinstance(failure, int) else 200

        def getheader(self, name, default=None):
            return "5" if name == "Content-Length" and failure == "truncated" else default

        def read1(self, size):
            return b""

    class Connection:
        sock = None

        def __init__(self, host, ip, timeout):
            pass

        def request(self, *args, **kwargs):
            if failure == "timeout":
                raise TimeoutError("Synthetic timeout")

        def getresponse(self):
            return Response()

        def close(self):
            closed.append(True)

    resolver = lambda *a, **kw: [(2, 1, 6, "", ("8.8.8.8", 443))]
    expected = TimeoutError if failure == "timeout" else OSError
    with pytest.raises(expected):
        http_client.fetch_public("https://cbr.ru/press/synthetic", {"cbr.ru"},
                                 resolver=resolver, connection_factory=Connection)
    assert closed == [True]


def test_malformed_html_valueless_class_does_not_escape_as_attribute_error():
    html = b"<title>Synthetic</title><article><div class><p>Synthetic body</p></div></article>"
    news = import_url("https://cbr.ru/press/synthetic", fetcher=lambda url, hosts: (
        html, {"final_url": url, "content_type": "text/html"}))
    assert news.body_text == "Synthetic body"
