"""Реальная HTTP/XML-диагностика. Не сохраняет тексты публикаций.

Ведомости и РБК не запрашиваются: требуется разрешение на автоматическое извлечение.
"""

import argparse
from concurrent.futures import ThreadPoolExecutor

from .collector import SOURCES, collect, open_database, utc_now, write_json


def check(source):
    # Отдельная временная БД для каждого потока; после проверки записи исчезают.
    conn = open_database(':memory:')
    try:
        return collect([source], conn)[0]
    finally:
        conn.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', default='data/source_checks.json')
    args = parser.parse_args(argv)
    sources = list(SOURCES.values())
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(check, sources))
    report = dict(finished_at=utc_now(), checks=results, skipped=[dict(
        source='Ведомости', url='https://www.vedomosti.ru/rss/rubric/economics',
        reason='Не выполнялся запрос ленты: п. 1.4 правил требует разрешения'), dict(
        source='РБК', url='https://rssexport.rbc.ru/rbcnews/news/30/full.rss',
        reason='Повторная проверка правил выявила требование разрешения на автоматическое извлечение'), dict(
        source='MOEX RSS', url='https://moex.com/export/news.aspx?cat=100',
        reason='Временно не опрашивается по решению команды; прежний TLS-сбой описан отдельно, ISS не проверялся')])
    write_json(args.output, report)
    for result in results:
        print(result)
    return 0 if all(result['status'] == 'ok' for result in results) else 1


if __name__ == '__main__':
    raise SystemExit(main())
