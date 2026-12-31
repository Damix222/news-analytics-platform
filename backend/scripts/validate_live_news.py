"""NEWS-03 QA harness. Existing CBR RSS -> isolated v2 runtime -> real loopback HTTP routes.

No LLM calls, full-article downloads, production writes or synthetic-demo seed.
Creates a NEW output directory; never replaces an existing runtime.
Re-check the linked source terms before reuse; robots permission is not a license.
"""

import argparse
from contextlib import contextmanager
import socket
import threading
import time
import json
from pathlib import Path
from urllib.robotparser import RobotFileParser

import httpx
import uvicorn

from app.api.dependencies import get_company_repository
from app.config import Settings
from app.contracts import NewsItem, NewsPage
from app.demo.companies import SyntheticCompanyRepository
from app.main import create_app
from app.modules.news.collector import SOURCES, fetch_feed, parse_feed, utc_now, write_json
from app.modules.news.http_client import fetch_public
from app.modules.news.ranking import rank_news
from app.modules.news.service import to_news_item
from app.storage.news_runtime import SCHEMA_VERSION, NewsRuntimeRepository, initialize_runtime

COMPANY_IDS = ('U_10101', 'U_20202', 'U_30303')


@contextmanager
def local_http_client(app):
    """Serve only the existing FastAPI app on a reserved loopback socket."""
    listener = socket.socket()
    listener.bind(('127.0.0.1', 0))
    listener.listen(128)
    port = listener.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, log_level='error', access_log=False))
    worker = threading.Thread(target=server.run, kwargs={'sockets': [listener]}, daemon=True)
    worker.start()
    try:
        deadline = time.monotonic() + 10
        while not server.started and worker.is_alive() and time.monotonic() < deadline:
            time.sleep(0.02)
        if not server.started:
            raise RuntimeError('Local QA Uvicorn did not start within 10 seconds')
        with httpx.Client(base_url=f'http://127.0.0.1:{port}', timeout=5, trust_env=False) as client:
            yield client
    finally:
        server.should_exit = True
        worker.join(timeout=10)
        listener.close()
        if worker.is_alive():
            raise RuntimeError('Local QA Uvicorn did not stop')


def validate(output_dir, news_url=None):
    output = Path(output_dir).resolve()
    # Refuse reuse before network or writes: this QA command cannot select an
    # existing production or synthetic runtime. All new files stay under output.
    output.mkdir(parents=True, exist_ok=False)
    source = SOURCES['cbr']
    robots_url = 'https://www.cbr.ru/robots.txt'
    robots_bytes, robots_http = fetch_public(robots_url, {'www.cbr.ru'}, max_bytes=256 * 1024)
    robots = RobotFileParser()
    robots.parse(robots_bytes.decode('utf-8-sig').splitlines())
    if not robots.can_fetch('SteelAlgorithms-NewsPrototype/0.1', source.url):
        raise ValueError('CBR robots policy disallows the registered RSS; no feed request made')
    data, metadata = fetch_feed(source)
    fetched_at = utc_now()
    articles, total, skipped = parse_feed(data, source, fetched_at)
    if news_url is not None:
        candidates = [article for article in articles if article['url'] == news_url]
    else:
        # Select from actual feed contents, never from fixtures or a fixed title.
        rates = [article for article in articles if 'interest_rates' in to_news_item(article).topics]
        candidates = rates or articles
    if not candidates:
        raise ValueError('No matching real publication in the current registered RSS')
    article = max(candidates, key=lambda row: (row['published_at'] or '', row['url']))
    item = to_news_item(article)
    again = to_news_item(dict(article, fetched_at=utc_now()))
    identities = ('news_id', 'source_url', 'content_fingerprint', 'topics')
    assert all(getattr(item, key) == getattr(again, key) for key in identities)
    assert item.body_text == ''  # Only RSS description was obtained.

    path = output / 'runtime.sqlite'
    initialize_runtime(path)
    repository = NewsRuntimeRepository(path)
    assert repository.save(item) == item
    assert repository.save(again) == item
    # Deliberately changed incoming DTO for the SAME identity: the first stored
    # record must be returned, without overwriting even its fetched_at/summary.
    changed = item.model_copy(update={'summary': None, 'topics': [], 'fetched_at': again.fetched_at})
    assert repository.save(changed) == item
    assert NewsRuntimeRepository(path).get_by_id(item.news_id) == item
    ranking_as_of, saved = repository.snapshot()
    assert saved == [item] and ranking_as_of >= item.fetched_at

    profiles = SyntheticCompanyRepository()
    companies = profiles.get_by_ids(COMPANY_IDS)
    assert {company.company_id for company in companies} == set(COMPANY_IDS)
    results = []
    for company in companies:
        for role in ('ceo', 'cfo'):
            ranked = rank_news(saved, company, role, ranking_as_of)
            assert ranked == rank_news(saved, company, role, ranking_as_of)
            row = ranked[0]
            assert row.rank_score == sum(reason.points for reason in row.relevance_reasons)
            assert not {reason.feature for reason in row.relevance_reasons} & {'region_match', 'counterparty_match'}
            results.append(row.model_dump(mode='json', exclude={'news'}))

    settings = Settings(demo_mode=True, synthetic_demo_mode=False, runtime_db_path=path,
                        analysis_execution_mode='disabled')
    app = create_app(settings)
    # Only company data are injected. Actor resolution, access, runtime lease,
    # NewsFeedService, ranker, HTTP models and news repository remain unchanged.
    app.dependency_overrides[get_company_repository] = lambda: profiles
    routes = {route.path: getattr(route, 'methods', set()) for route in app.routes}
    http = {'transport': 'Uvicorn loopback HTTP', 'synthetic_demo_mode': False,
            'company_repository': 'existing SyntheticCompanyRepository via DI',
            'public_import_implemented': 'POST' in routes.get('/api/v1/news/import', set()),
            'public_refresh_implemented': 'POST' in routes.get('/api/v1/news/refresh', set())}
    with local_http_client(app) as client:
        header = {'X-Demo-Actor-Id': 'demo_ceo'}
        detail = client.get('/api/v1/news/' + item.news_id, headers=header)
        assert detail.status_code == 200 and NewsItem.model_validate(detail.json()) == item
        http['detail_status'] = detail.status_code
        feed_statuses = []
        for expected in results:
            params = {'company_id': expected['company_id'], 'ranking_as_of': ranking_as_of.isoformat()}
            response = client.get('/api/v1/news', params=params,
                                  headers={'X-Demo-Actor-Id': 'demo_' + expected['role']})
            assert response.status_code == 200
            page = NewsPage.model_validate(response.json())
            assert page.total == 1 and page.ranking_as_of == ranking_as_of
            assert page.items[0].news == item
            assert page.items[0].model_dump(mode='json', exclude={'news'}) == expected
            repeat = client.get('/api/v1/news', params=params,
                                headers={'X-Demo-Actor-Id': 'demo_' + expected['role']})
            assert repeat.json() == response.json()
            feed_statuses.append(response.status_code)
        http['six_feed_statuses'] = feed_statuses
        http['unauthenticated_status'] = client.get('/api/v1/news/' + item.news_id).status_code
        http['forbidden_company_status'] = client.get('/api/v1/news', params={'company_id': 'U_NOT_ALLOWED'}, headers=header).status_code
        http['unknown_news_status'] = client.get('/api/v1/news/news_unknown', headers=header).status_code
        http['ready_status'] = client.get('/api/v1/ready').status_code
        assert (http['unauthenticated_status'], http['forbidden_company_status'], http['unknown_news_status']) == (401, 403, 404)
    assert NewsRuntimeRepository(path).get_by_id(item.news_id) == item
    report = {
        'checked_at': utc_now(), 'source_id': source.key, 'feed_url': source.url,
        'http_source': metadata, 'robots_url': robots_url, 'robots_http': robots_http,
        'robots_allows_feed': True, 'feed_entries': total, 'accepted': len(articles), 'skipped': skipped,
        'news': item.model_dump(mode='json', exclude={'summary', 'body_text'}),
        'summary_characters': len(item.summary or ''), 'body_characters': len(item.body_text),
        'summary_origin': 'RSS description (limited by existing parser), not full article',
        'stable_fields': list(identities), 'first_record_unchanged': True, 'saved_rows': len(saved),
        'runtime_schema': SCHEMA_VERSION, 'reopened': True, 'ranking_as_of': ranking_as_of.isoformat(),
        'profiles': [{'company_id': company.company_id, 'okved_code': company.okved_code,
                      'loa': company.product_flags.loa, 'synthetic': True} for company in companies],
        'ranking': results, 'http': http, 'llm_called': False,
        'scope': 'live source + isolated real SQLite + real loopback news routes + synthetic company DI; not production Live AI E2E',
    }
    write_json(output / 'validation.json', report)
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output-dir', required=True, type=Path, help='A NEW local directory; never use an existing runtime')
    parser.add_argument('--news-url', help='Exact URL of a publication currently present in the CBR RSS')
    args = parser.parse_args(argv)
    report = validate(args.output_dir, args.news_url)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
