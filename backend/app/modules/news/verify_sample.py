"""Проверка сохранённой выборки; --check-links дополнительно делает реальные GET."""

import argparse
import json
import sqlite3
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from http.client import HTTPException

from .collector import (PRIMARY_SOURCES, business_relevance, normalize_date,
                            normalize_url, read_articles, utc_now, write_json)
from .http_client import ForbiddenURL, fetch_public


LINK_HOSTS = {
    'cbr': frozenset({'cbr.ru', 'www.cbr.ru'}),
    'tass': frozenset({'tass.ru', 'www.tass.ru'}),
    'ecb': frozenset({'ecb.europa.eu', 'www.ecb.europa.eu'}),
}


def check_link(article):
    result = dict(url=article['url'], source_id=article['source_id'], checked_at=utc_now())
    try:
        allowed_hosts = LINK_HOSTS.get(article['source_id'])
        if allowed_hosts is None:
            raise ForbiddenURL('Unknown source is not enabled for link checks')
        _, metadata = fetch_public(article['url'], allowed_hosts, headers_only=True)
        result.update(metadata)
    except (OSError, HTTPException, ValueError) as exc:
        result.update(error_type=type(exc).__name__, error=str(exc))
    return result


def verify_saved_sample(data_dir='data', source_ids=PRIMARY_SOURCES):
    directory = Path(data_dir)
    sample = json.loads((directory / 'sample_10.json').read_text(encoding='utf-8'))
    all_articles = json.loads((directory / 'news.json').read_text(encoding='utf-8'))

    def require(condition, message):
        if not condition:
            raise ValueError(message)

    require(len(sample) == 10, f'В выборке {len(sample)}, нужно 10')
    require(len({a['url'] for a in sample}) == len(sample), 'Повторы в выборке')
    require(len({a['url'] for a in all_articles}) == len(all_articles), 'Повторы в экспорте')
    # Режим ro: проверка не создаёт БД при опечатке в пути.
    with closing(sqlite3.connect((directory / 'news.sqlite3').resolve().as_uri() + '?mode=ro', uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        require(conn.execute('PRAGMA integrity_check').fetchone()[0] == 'ok', 'Повреждена SQLite')
        require(read_articles(conn) == all_articles, 'SQLite и JSON различаются')
    by_url = {a['url']: a for a in all_articles}
    review = []
    for article in sample:
        require(article == by_url.get(article['url']), 'Выборка отличается от полного экспорта')
        require(article['source_id'] in source_ids, 'Неожиданный источник выборки')
        require(bool(article['title'] and article['source'] and article['category']), 'Отсутствуют обязательные поля')
        require(normalize_url(article['url'], article['feed_url']) == article['url'], 'Плохая ссылка')
        require(bool(article['published_at']) and normalize_date(article['published_at']) == article['published_at'], 'Не подтверждена дата публикации')
        require(bool(article['fetched_at']) and normalize_date(article['fetched_at']) == article['fetched_at'], 'Не подтверждена дата получения')
        require(isinstance(article['summary'], str), 'Описание должно быть строкой')
        reason = business_relevance(article)
        require(bool(reason), 'Нет признака экономической релевантности')
        review.append(dict(url=article['url'], title=article['title'],
                           source_category=article['source_category'],
                           relevance_basis=reason))
    report = dict(checked_at=utc_now(), status='ok', sample_count=len(sample),
                  total_saved=len(all_articles), sqlite_json_match=True,
                  by_source=dict(Counter(a['source_id'] for a in sample)),
                  by_category=dict(Counter(a['category'] for a in sample)),
                  missing_summaries=sum(not a['summary'] for a in sample),
                  relevance_method='Рубрика и происхождение; смысл заголовков проверяется отдельно в SAMPLE_REVIEW.md',
                  relevance_checks=review)
    return sample, report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check-links', action='store_true')
    parser.add_argument('--data-dir', default='data')
    parser.add_argument('--sample-sources', nargs='+', default=list(PRIMARY_SOURCES))
    args = parser.parse_args(argv)
    try:
        sample, report = verify_saved_sample(args.data_dir, args.sample_sources)
    except (OSError, ValueError, KeyError, sqlite3.Error) as exc:
        print(f'Проверка выборки не пройдена: {exc}')
        return 1
    if args.check_links:
        with ThreadPoolExecutor(max_workers=2) as pool:
            report['links'] = list(pool.map(check_link, sample))
        if not all(link.get('http_status') == 200 for link in report['links']):
            report['status'] = 'link_errors'
    target = 'sample_link_checks.json' if args.check_links else 'sample_verification.json'
    write_json(Path(args.data_dir) / target, report)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report['status'] == 'ok' else 1


if __name__ == '__main__':
    raise SystemExit(main())
