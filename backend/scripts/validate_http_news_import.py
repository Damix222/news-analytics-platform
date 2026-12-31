"""One local NEWS-HTTP-01 E2E: real catalog + CBR article + NEW private runtime.

Recheck CBR about/user_agreement before running. No LLM, synthetic fallback,
production runtime writes or article text in the JSON report. Stop on refusal.
"""

import argparse
from hashlib import sha256
import json
from pathlib import Path
from urllib.robotparser import RobotFileParser

from app.config import Settings
from app.contracts import NewsItem, NewsPage
from app.main import create_app
from app.modules.news.collector import SOURCES, fetch_feed, parse_feed, utc_now
from app.modules.news.http_client import fetch_public
from app.modules.news.service import to_news_item
from app.storage.news_runtime import NewsRuntimeRepository, initialize_runtime
from scripts.build_catalog import validate_private_output
from scripts.validate_live_news import COMPANY_IDS, local_http_client


def validate(output_dir, catalog_path, catalog_sha256, news_url=None):
    output = Path(output_dir).absolute()
    # Use the existing private-output policy, including junction/Git ancestry
    # checks. Never adopt an existing folder or open a pre-existing news runtime.
    validate_private_output(output / "runtime.sqlite", "output")
    output.mkdir(parents=True, exist_ok=False)
    settings = Settings(demo_mode=True, synthetic_demo_mode=False,
                        catalog_db_path=Path(catalog_path).resolve(),
                        catalog_expected_sha256=catalog_sha256,
                        runtime_db_path=output / "runtime.sqlite",
                        analysis_execution_mode="disabled")
    app = create_app(settings)
    meta = app.state.company_repository.verify()
    assert {profile.company_id for profile in app.state.company_repository.get_by_ids(COMPANY_IDS)} == set(COMPANY_IDS)
    robots_data, robots_http = fetch_public("https://www.cbr.ru/robots.txt", {"www.cbr.ru"}, max_bytes=256 * 1024)
    robots = RobotFileParser()
    robots.parse(robots_data.decode("utf-8-sig").splitlines())
    agent = "SteelAlgorithms-News/0.2"
    if news_url is None:
        source = SOURCES["cbr"]
        if not robots.can_fetch(agent, source.url):
            raise ValueError("Source policy refuses the RSS request")
        data, _ = fetch_feed(source)
        articles, _, _ = parse_feed(data, source, utc_now())
        candidates = [article for article in articles if "interest_rates" in to_news_item(article).topics]
        if not candidates:
            raise ValueError("No rates publication in the current official RSS")
        news_url = max(candidates, key=lambda article: (article["published_at"] or "", article["url"]))["url"]
    if not robots.can_fetch(agent, news_url):
        raise ValueError("Source policy refuses the article request")
    initialize_runtime(settings.runtime_db_path)
    report = {
        "checked_at": utc_now(), "source_url": news_url,
        "transport": "Uvicorn loopback HTTP; unmodified pinned HTTPS importer",
        "catalog_schema": meta["schema_version"], "catalog_etl": meta["etl_version"],
        "synthetic_demo_mode": False, "dependency_overrides": False, "llm_called": False,
        "robots_http": robots_http["http_status"], "robots_allows_article": True,
        "news_id": None, "feeds": [],
    }
    try:
        with local_http_client(app) as client:
            headers = {"X-Demo-Actor-Id": "demo_ceo"}
            imported = client.post("/api/v1/news/import", headers=headers, json={"url": news_url}, timeout=30)
            report["import_status"] = imported.status_code
            if imported.status_code != 201:
                report["import_error_code"] = imported.json()["error"]["code"]
                raise ValueError("Live HTTP import failed; no article substituted")
            item = NewsItem.model_validate(imported.json())
            report.update(news_id=item.news_id, source_url=item.source_url,
                          published_at=item.published_at.isoformat() if item.published_at else None,
                          fetched_at=item.fetched_at.isoformat(), topics=item.topics,
                          body_characters=len(item.body_text), summary_characters=len(item.summary or ""))
            detail = client.get("/api/v1/news/" + item.news_id, headers=headers)
            report["detail_status"] = detail.status_code
            assert detail.status_code == 200 and detail.json() == imported.json()
            for company_id in COMPANY_IDS:
                for role in ("ceo", "cfo"):
                    response = client.get("/api/v1/news", params={"company_id": company_id},
                                          headers={"X-Demo-Actor-Id": "demo_" + role})
                    assert response.status_code == 200
                    page = NewsPage.model_validate(response.json())
                    assert page.total == 1 and page.items[0].news == item
                    row = page.items[0]
                    assert row.rank_score == sum(reason.points for reason in row.relevance_reasons)
                    report["feeds"].append(dict(company_id=company_id, role=role,
                                                status=response.status_code, news_present=True,
                                                score=row.rank_score, level=row.relevance_level))
            repeated = client.post("/api/v1/news/import", headers=headers, json={"url": news_url}, timeout=30)
            report["duplicate_status"] = repeated.status_code
            assert repeated.status_code == 200 and repeated.json() == imported.json()
            report["unauthenticated_status"] = client.post("/api/v1/news/import", json={"url": news_url}).status_code
            assert report["unauthenticated_status"] == 401
            report["ready_status"] = client.get("/api/v1/ready").status_code
        # Reopen only the newly created QA store after Uvicorn released its lease.
        rows = NewsRuntimeRepository(settings.runtime_db_path).snapshot()[1]
        report["saved_rows"] = len(rows)
        assert rows == [item]
        report["catalog_unchanged"] = sha256(settings.catalog_db_path.read_bytes()).hexdigest() == catalog_sha256.lower()
        assert report["catalog_unchanged"]
        report["completed"] = True
        return report
    finally:
        (output / "validation.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", required=True, type=Path, help="A NEW private directory outside Git")
    parser.add_argument("--catalog-path", required=True, type=Path)
    parser.add_argument("--catalog-sha256", required=True, help="Trusted delivery checksum; do not derive trust from this run")
    parser.add_argument("--news-url", help="Permitted CBR article; omitted selects a rates publication from the official RSS")
    args = parser.parse_args()
    report = validate(args.output_dir, args.catalog_path, args.catalog_sha256, args.news_url)
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
