"""Независимый RSS/Atom-прототип. Только стандартная библиотека Python."""

import argparse
import json
import os
import re
import sqlite3
import tempfile
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlsplit, urlunsplit


@dataclass(frozen=True)
class Source:
    key: str
    name: str
    url: str
    category: str


SOURCES = {
    'cbr': Source('cbr', 'Банк России — пресс-служба',
                  'https://www.cbr.ru/rss/RssPress', 'Регулирование'),
    'ecb': Source('ecb', 'Европейский центральный банк (ЕЦБ)',
                  'https://www.ecb.europa.eu/rss/statpress.html', 'Макроэкономика'),
    'tass': Source('tass', 'ТАСС', 'https://tass.ru/rss/v2.xml', 'Экономика и бизнес'),
}
MAX_BYTES = 5 * 1024 * 1024
ATOM = '{http://www.w3.org/2005/Atom}'
PRIMARY_SOURCES = ('cbr', 'tass')


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


class TextCleaner(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.hidden = 0

    def handle_starttag(self, tag, attrs):
        if tag in ('script', 'style'):
            self.hidden += 1

    def handle_endtag(self, tag):
        if tag in ('script', 'style') and self.hidden:
            self.hidden -= 1

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def clean_html(value):
    parser = TextCleaner()
    parser.feed(value or '')
    return ' '.join(' '.join(parser.parts).split())


def normalize_url(value, base):
    if not value or not value.strip():
        return ''
    parts = urlsplit(urljoin(base, value.strip()))
    if parts.scheme not in ('http', 'https') or not parts.hostname:
        return ''
    # Query сохраняется: у ЦБ именно в нём находится идентификатор статьи.
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(),
                       parts.path, parts.query, ''))


def normalize_date(value):
    if not value:
        return None
    try:
        dt = parsedate_to_datetime(value)
    except (ValueError, TypeError, OverflowError):
        try:
            dt = datetime.fromisoformat(value.strip().replace('Z', '+00:00'))
        except (ValueError, TypeError):
            return None
    # Не придумываем часовой пояс, если источник его не прислал.
    if dt.tzinfo is None:
        return None
    return dt.astimezone(timezone.utc).isoformat(timespec='seconds')


def category_for(title, fallback):
    """Простая локальная разметка по заголовку, не AI-классификация."""
    title = title.lower()
    for words, category in [
        (('санкц', 'манипулир', 'лиценз', 'регулир'), 'Регулирование'),
        (('ключев', 'процентн', 'вклад'), 'Процентные ставки'),
        (('торгов', 'экспорт', 'импорт'), 'Внешняя торговля'),
        (('валют', 'курс руб', 'доллар', 'юан'), 'Валютный рынок'),
        (('облигац', 'ценных бумаг', 'ценные бумаги', 'индекс', 'торгах'), 'Финансовые рынки'),
        (('нефт', 'газ', 'металл'), 'Сырьевые рынки'),
        (('техосмотр', 'минтранс', 'перевоз'), 'Транспорт и инфраструктура'),
        (('системно значим', 'банков', 'кредитных организаций'), 'Банковский сектор'),
        (('китайским бизнес', 'промышлен', 'производств'), 'Промышленность и бизнес'),
    ]:
        if any(word in title for word in words):
            return category
    if re.search(r'\bакци[яиюйе]\w*\b', title):
        return 'Финансовые рынки'
    return fallback


def business_relevance(article):
    """Признак по происхождению/рубрике; не анализ полного текста и не AI."""
    parts = urlsplit(article.get('url', ''))
    host = (parts.hostname or '').lower()
    source_id = article.get('source_id')
    if source_id == 'tass' and host in ('tass.ru', 'www.tass.ru') and parts.path.startswith('/ekonomika/'):
        return 'Экономическая рубрика ТАСС /ekonomika/'
    if source_id == 'cbr' and host in ('cbr.ru', 'www.cbr.ru') and parts.path.lower().startswith('/press/'):
        if re.search(r'\bмонет(?:а|ы|у|е|ой|ами|ах)?\b', article.get('title', '').lower()):
            return None  # Сувенирные выпуски не нужны в бизнес-выборке.
        return 'Официальный финансовый регулятор: пресс-релиз Банка России'
    if source_id == 'ecb' and host == 'www.ecb.europa.eu' and article.get('feed_url') == SOURCES['ecb'].url:
        return 'Статистическая RSS ЕЦБ: международный финансовый контекст'
    return None


def parse_feed(data, source, fetched_at=None):
    if len(data) > MAX_BYTES:
        raise ValueError('RSS больше допустимых 5 MiB')
    # Не нужны DTD/сущности для RSS; отсекаем их до XML-разбора.
    upper = data.replace(b'\x00', b'').upper()
    if b'<!DOCTYPE' in upper or b'<!ENTITY' in upper:
        raise ValueError('DTD и ENTITY не поддерживаются')
    root = ET.fromstring(data)
    if root.tag == 'rss' and root.find('channel') is not None:
        entries, ns = root.findall('./channel/item'), ''
    elif root.tag == ATOM + 'feed':
        entries, ns = root.findall(ATOM + 'entry'), ATOM
    else:
        raise ValueError('Ответ не является поддерживаемой RSS 2.0/Atom лентой')
    articles = []
    skipped = 0
    fetched_at = fetched_at or utc_now()
    for item in entries:
        title = clean_html(item.findtext(ns + 'title'))
        if ns:
            link = next((el.get('href') for el in item.findall(ns + 'link')
                         if el.get('rel', 'alternate') == 'alternate'
                         and el.get('href')), '')
            raw_date = item.findtext(ns + 'published') or item.findtext(ns + 'updated')
            guid = item.findtext(ns + 'id')
            summary = item.findtext(ns + 'summary') or ''
            content = item.find(ns + 'content')
            if not summary and content is not None:
                summary = ET.tostring(content, encoding='unicode')
            source_category = next((el.get('term') for el in item.findall(ns + 'category')
                                    if el.get('term')), '')
        else:
            link = item.findtext('link') or ''
            raw_date = item.findtext('pubDate')
            guid = item.findtext('guid')
            summary = item.findtext('description') or ''
            source_category = item.findtext('category') or ''
        try:
            url = normalize_url(link, source.url)
        except ValueError:
            url = ''
        if not title or not url:
            skipped += 1
            continue
        if source.key == 'tass' and '/ekonomika/' not in url:
            skipped += 1
            continue
        article = dict(
            source_id=source.key, source=source.name, title=title, url=url,
            published_at=normalize_date(raw_date), published_raw=raw_date,
            guid=(guid or '').strip() or None,
            category=category_for(title, source.category),
            source_category=clean_html(source_category),
            summary=clean_html(summary)[:200 if source.key == 'tass' else 600],
            fetched_at=fetched_at,
            feed_url=source.url,
        )
        if source.key in SOURCES and not business_relevance(article):
            skipped += 1
            continue
        articles.append(article)
    return articles, len(entries), skipped


def fetch_feed(source, timeout=15, attempts=2):
    """Registered RSS only: pinned HTTPS, per-hop robots and bounded retries."""
    # Local import avoids the shared transport's MAX_BYTES import cycle.
    from .http_client import SourceHTTPError, fetch_public
    from .rss_policy import FeedPolicy, source_hosts

    if attempts < 1 or timeout <= 0:
        raise ValueError('attempts and timeout must be positive')
    hosts = source_hosts(source)
    policy = FeedPolicy(hosts, timeout)
    for attempt in range(attempts):
        try:
            data, metadata = fetch_public(source.url, hosts, timeout=timeout,
                                          max_bytes=MAX_BYTES, before_request=policy)
            return data, dict(metadata, attempts=attempt + 1)
        except (OSError, HTTPException) as exc:
            if isinstance(exc, SourceHTTPError) and exc.code not in (408, 429, 500, 502, 503, 504):
                raise
            if attempt + 1 == attempts:
                raise
            time.sleep(1)
    raise AssertionError('unreachable')


def open_database(path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute('''CREATE TABLE IF NOT EXISTS articles (
        url TEXT PRIMARY KEY, source_id TEXT NOT NULL, source TEXT NOT NULL,
        title TEXT NOT NULL, published_at TEXT, published_raw TEXT, guid TEXT,
        category TEXT NOT NULL, source_category TEXT, summary TEXT NOT NULL,
        fetched_at TEXT NOT NULL, feed_url TEXT NOT NULL,
        UNIQUE(source_id, guid))''')
    conn.commit()
    return conn


def save_articles(conn, articles):
    added = 0
    with conn:
        for article in articles:
            columns = ', '.join(article)
            placeholders = ', '.join('?' for _ in article)
            cursor = conn.execute(
                f'INSERT INTO articles ({columns}) VALUES ({placeholders}) '
                'ON CONFLICT DO NOTHING', tuple(article.values()))
            added += cursor.rowcount
    return added


def collect(sources, conn, fetcher=fetch_feed):
    results = []
    for source in sources:
        result = dict(source_id=source.key, source=source.name, feed_url=source.url,
                      checked_at=utc_now(), http_status=None)
        try:
            data, metadata = fetcher(source)
            result.update(metadata)
            articles, count, skipped = parse_feed(data, source, utc_now())
            # Ошибки диска/SQLite не маскируются под ошибку источника.
        except (URLError, TimeoutError, ConnectionError, OSError, HTTPException,
                ValueError, ET.ParseError) as exc:
            result.update(status='error', error_type=type(exc).__name__, error=str(exc))
            if isinstance(exc, HTTPError) or hasattr(exc, 'code'):
                result['http_status'] = exc.code
        else:
            inserted = save_articles(conn, articles)
            dates = [a['published_at'] for a in articles if a['published_at']]
            result.update(status='ok' if articles else 'empty', feed_entries=count,
                          accepted=len(articles), skipped=skipped, inserted=inserted,
                          duplicates=len(articles) - inserted,
                          missing_dates=sum(a['published_at'] is None for a in articles),
                          missing_summaries=sum(not a['summary'] for a in articles),
                          oldest_publication=min(dates) if dates else None,
                          newest_publication=max(dates) if dates else None)
        results.append(result)
    return results


def read_articles(conn):
    return [dict(row) for row in conn.execute(
        'SELECT * FROM articles ORDER BY published_at DESC, url')]


def refresh_categories(conn):
    """Обновляет только локальную разметку, сохраняя исходные поля и fetched_at."""
    updated = 0
    with conn:
        for article in read_articles(conn):
            source = SOURCES.get(article['source_id'])
            if source:
                category = category_for(article['title'], source.category)
                if category != article['category']:
                    conn.execute('UPDATE articles SET category = ? WHERE url = ?',
                                 (category, article['url']))
                    updated += 1
    return updated


def select_business_sample(articles, source_ids=PRIMARY_SOURCES, limit=10):
    candidates = [a for a in articles if a['source_id'] in source_ids
                  and a['published_at'] and business_relevance(a)]
    return select_sample(candidates, limit)


def select_sample(articles, limit=10):
    """По очереди берём новости разных источников из отсортированного списка."""
    groups = {}
    for article in articles:
        groups.setdefault(article['source_id'], []).append(article)
    selected = []
    while len(selected) < limit:
        before = len(selected)
        for group in groups.values():
            if group and len(selected) < limit:
                selected.append(group.pop(0))
        if len(selected) == before:
            break
    return selected


def write_json(path, data):
    """Замена файла только после успешной записи UTF-8 JSON."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8',
                                         dir=path.parent, delete=False) as stream:
            temporary = stream.name
            json.dump(data, stream, ensure_ascii=False, indent=2)
            stream.write('\n')
        os.replace(temporary, path)
    finally:
        if temporary and os.path.exists(temporary):
            os.unlink(temporary)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--sources', nargs='+', choices=SOURCES, default=list(PRIMARY_SOURCES))
    parser.add_argument('--db', default='data/news.sqlite3')
    parser.add_argument('--output-dir', default='data')
    parser.add_argument('--contract-export', action='store_true',
                        help='Also export existing backend NewsItem DTOs (requires backend dependencies)')
    parser.add_argument('--sample-sources', nargs='+', choices=SOURCES,
                        default=list(PRIMARY_SOURCES),
                        help='Источники выборки; по умолчанию российские ЦБ + ТАСС')
    args = parser.parse_args(argv)
    try:
        conn = open_database(args.db)
        try:
            results = collect([SOURCES[key] for key in dict.fromkeys(args.sources)], conn)
            reclassified = refresh_categories(conn)
            articles = read_articles(conn)
        finally:
            conn.close()
        output = Path(args.output_dir)
        write_json(output / 'last_run.json', dict(finished_at=utc_now(), sources=results,
                                                 total_saved=len(articles),
                                                 categories_updated=reclassified,
                                                 sample_sources=args.sample_sources))
        write_json(output / 'news.json', articles)
        write_json(output / 'sample_10.json', select_business_sample(articles, args.sample_sources))
        if args.contract_export:
            from .service import adapt_unique
            write_json(output / 'news_items.json', [item.model_dump(mode='json')
                                                   for item in adapt_unique(articles)])
        print(json.dumps(dict(sources=results, total_saved=len(articles)),
                         ensure_ascii=False, indent=2))
        # Частичный успех явно сигнализируется, сохранённые новости остаются доступны.
        return 0 if all(r['status'] == 'ok' for r in results) else 1
    except (OSError, sqlite3.Error) as exc:
        print(f'Ошибка сохранения: {exc}')
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
