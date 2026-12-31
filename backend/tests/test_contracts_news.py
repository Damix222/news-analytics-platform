import pytest
from pydantic import ValidationError

from app.contracts import NewsImportRequest, NewsItem, NewsPage, RankedNews, RelevanceReason


@pytest.mark.parametrize("score,level,features", [
    (0, "low", []), (1, "low", [("freshness", 1)]),
    (2, "low", [("freshness", 2)]), (3, "medium", [("product_match", 3)]),
    (5, "medium", [("product_match", 3), ("freshness", 2)]),
    (6, "high", [("industry_match", 4), ("freshness", 2)]),
    (16, "high", [("industry_match", 4), ("product_match", 3), ("counterparty_match", 3), ("region_match", 2), ("role_priority", 2), ("freshness", 2)]),
])
def test_ranker_score_structure_and_thresholds(contract_json, score, level, features):
    # Precomputed synthetic scores; this does not run or test a ranking algorithm.
    data = contract_json("ranked-news")
    data.update(rank_score=score, relevance_level=level, relevance_reasons=[
        dict(feature=feature, explanation="Synthetic", points=points, source_ref="news:news_demo_001")
        for feature, points in features
    ])
    assert RankedNews.model_validate(data).rank_score == score
    data["relevance_level"] = "low" if level != "low" else "high"
    with pytest.raises(ValidationError):
        RankedNews.model_validate(data)


@pytest.mark.parametrize("field,value", [("rank_score", -1), ("rank_score", 17), ("rank_score", 6), ("ranking_version", "ranker_v2"), ("role", "admin")])
def test_ranked_news_rejects_inconsistency(contract_json, field, value):
    data = contract_json("ranked-news")
    data[field] = value
    with pytest.raises(ValidationError):
        RankedNews.model_validate(data)


@pytest.mark.parametrize("field,value", [("feature", "llm_guess"), ("points", 2), ("source_ref", None), ("source_ref", " ")])
def test_reason_rejects_unknown_feature_wrong_weight_or_missing_source(contract_json, field, value):
    data = contract_json("relevance-reason")
    data[field] = value
    with pytest.raises(ValidationError):
        RelevanceReason.model_validate(data)


def test_duplicate_feature_is_not_counted_twice(contract_json):
    data = contract_json("ranked-news")
    data["relevance_reasons"].append(data["relevance_reasons"][0])
    data["rank_score"] += 3
    with pytest.raises(ValidationError):
        RankedNews.model_validate(data)


@pytest.mark.parametrize("field,value", [("ranking_as_of", "2026-10-20T12:00:00"), ("limit", 101), ("limit", 0), ("offset", -1), ("total", -1), ("ranking_version", "future")])
def test_news_page_fields(contract_json, field, value):
    data = contract_json("news-page")
    data[field] = value
    with pytest.raises(ValidationError):
        NewsPage.model_validate(data)


@pytest.mark.parametrize("field", ["ranking_as_of", "ranking_version"])
def test_news_page_metadata_is_required(contract_json, field):
    data = contract_json("news-page")
    del data[field]
    with pytest.raises(ValidationError):
        NewsPage.model_validate(data)


@pytest.mark.parametrize("url", ["ftp://example.org/file", "not-a-url", ""])
def test_import_http_syntax(url):
    with pytest.raises(ValidationError):
        NewsImportRequest(url=url)


def test_import_syntax_does_not_claim_ssrf_protection():
    assert NewsImportRequest(url="http://127.0.0.1/private").url == "http://127.0.0.1/private"


def test_topics_remain_open_strings(contract_json):
    data = contract_json("news")
    data["topics"] = ["future_news_module_topic"]
    assert NewsItem.model_validate(data).topics == ["future_news_module_topic"]
