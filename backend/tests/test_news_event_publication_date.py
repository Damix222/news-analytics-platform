"""NEWS-DATE-02: incomplete event dates must never manufacture a timestamp.

The fixture copies only observed element names; all content is synthetic.
No event-specific fallback is justified by the observed HTML.
"""
from pathlib import Path

import pytest

from app.modules.news.url_import import import_url
from support.catalog_fixtures import catalog_path  # noqa: F401
from support.news_fixtures import runtime_clock, runtime_path  # noqa: F401
from test_news_import_api import FakeResponse, HEADER, import_api, site  # noqa: F401

HTML = (Path(__file__).parent / 'fixtures/news/cbr_event_publication.html').read_text(encoding='utf-8')
URL = 'https://www.cbr.ru/press/event/?id=synthetic'
STAMP = '2026-10-12T09:15:00Z'


def metadata(value=STAMP):
    return f'<meta property="article:published_time" content="{value}">'


def inserted(value):
    return HTML.replace('</head>', value + '</head>')


def imported(html=HTML, url=URL):
    return import_url(url, fetcher=lambda target, hosts: (
        html.encode('utf-8'), {'final_url': target, 'content_type': 'text/html'}))


def test_event_day_and_zoned_last_modified_do_not_establish_publication_instant():
    assert imported().published_at is None


@pytest.mark.parametrize('value', ['', '31 февраля 2026 года', '12.10.2026',
                                  '12 октября 2026 года 12:15'])
def test_missing_invalid_or_incomplete_event_day_stays_unknown(value):
    assert imported(HTML.replace('12 октября 2026 года', value)).published_at is None


@pytest.mark.parametrize('value', [STAMP, '2026-10-12T12:15:00+03:00'])
def test_explicit_zoned_publication_metadata_still_works(value):
    assert imported(inserted(metadata(value))).published_at.isoformat() == '2026-10-12T09:15:00+00:00'


@pytest.mark.parametrize('value', ['2026-10-12', '2026-10-12T12:15:00',
                                  '2026-02-31T12:15:00+03:00', 'broken'])
def test_invalid_or_unzoned_metadata_is_not_repaired_from_modified_or_day(value):
    assert imported(inserted(metadata(value))).published_at is None


def test_conflicting_publication_metadata_is_not_last_value_wins():
    assert imported(inserted(metadata() + metadata('2026-10-12T10:15:00Z'))).published_at is None


def test_modified_timestamp_cannot_override_explicit_publication_timestamp():
    html = inserted(metadata()).replace('Mon, 12 Oct 2026 09:15:00 GMT', 'Tue, 13 Oct 2026 10:00:00 GMT')
    assert imported(html).published_at.isoformat() == '2026-10-12T09:15:00+00:00'


@pytest.mark.parametrize('hidden', ['hidden', 'aria-hidden="true"',
                                   'style="display: none !important"', 'style="visibility:hidden"'])
@pytest.mark.parametrize('parent', [False, True])
def test_hidden_metadata_alone_is_unknown_and_does_not_conflict_with_visible(hidden, parent):
    hidden_meta = (f'<div {hidden}>{metadata()}</div>' if parent
                   else metadata().replace('<meta ', f'<meta {hidden} '))
    assert imported(inserted(hidden_meta)).published_at is None
    html = inserted(hidden_meta + metadata('2026-10-12T10:15:00Z'))
    assert imported(html).published_at.isoformat() == '2026-10-12T10:15:00+00:00'


@pytest.mark.parametrize('url', [URL, 'https://www.cbr.ru/press/other/?id=synthetic'])
def test_pr_like_note_on_unverified_template_does_not_enable_moscow_fallback(url):
    html = HTML.replace('</p></div>', '</p><p class="note">12.10.2026 12:15:00</p></div>')
    assert imported(html, url).published_at is None


def test_dates_in_body_comment_link_and_url_are_not_publication_fields():
    noise = ('<p>13.10.2026 10:00:00</p><!--2026-10-12T09:15:00Z-->'
             '<a href="/press/PR/?file=12102026_121500synthetic.htm">12.10.2026 12:15:00</a>')
    assert imported(HTML.replace('</body>', noise + '</body>'), URL + '&date=' + STAMP).published_at is None


def test_two_conflicting_day_only_fields_cannot_supply_a_timestamp():
    html = HTML.replace('</body>', '<div class="news-info-line">'
                        '<div class="news-info-line_date">13 октября 2026 года</div></div></body>')
    assert imported(html).published_at is None


@pytest.mark.parametrize('initial_meta', ['', metadata()])
def test_event_repeat_import_keeps_original_date_and_one_record(import_api, site, initial_meta):
    client, app = import_api
    site.reply = lambda target: FakeResponse(body=inserted(initial_meta).encode())
    first = client.post('/api/v1/news/import', json={'url': URL}, headers=HEADER)
    assert first.status_code == 201
    assert first.json()['published_at'] == (STAMP if initial_meta else None)
    site.reply = lambda target: FakeResponse(body=inserted(metadata('2026-10-12T10:15:00Z')).encode())
    repeated = client.post('/api/v1/news/import', json={'url': URL}, headers=HEADER)
    assert repeated.status_code == 200
    assert repeated.json() == first.json()
    assert len(app.state.news_repository.snapshot()[1]) == 1
