"""Synthetic HTML with CBR's observed field layout; no real article text/network."""
from pathlib import Path

import pytest

from app.modules.news.url_import import import_url
from support.catalog_fixtures import catalog_path  # noqa: F401
from support.news_fixtures import runtime_clock, runtime_path  # noqa: F401
from test_news_import_api import FakeResponse, HEADER, import_api, site  # noqa: F401

HTML = (Path(__file__).parent/'fixtures/news/cbr_press_publication.html').read_text(encoding='utf-8')
URL = 'https://www.cbr.ru/press/PR/?file=synthetic.htm'
EXPECTED = '2026-10-23T10:30:00+00:00'
NOTE = '<p class="note">23.10.2026 13:30:00</p>'
HIDDEN_STYLES = [
    'display:none', 'visibility:hidden', 'display: none !important',
    ' DISPLAY : NoNe ! IMPORTANT ; ', '\tViSiBiLiTy\n:\tHiDdEn ;',
    'color: red; display:/* test */none; padding: 0',
]


def imported(html=HTML, url=URL):
    return import_url(url, fetcher=lambda target, hosts: (
        html.encode('utf-8'), {'final_url': target, 'content_type': 'text/html'}))


def with_meta(value, html=HTML):
    return html.replace('<meta charset="utf-8">',
        '<meta charset="utf-8"><meta property="article:published_time" content="'+value+'">')


@pytest.mark.parametrize('style', HIDDEN_STYLES)
@pytest.mark.parametrize('where', ['note', 'parent', 'ancestor'])
def test_inline_hidden_sole_timestamp_stays_unknown(style, where):
    if where == 'note':
        html = HTML.replace(NOTE, NOTE.replace('<p ', f'<p style="{style}" '))
    elif where == 'parent':
        html = HTML.replace('<div class="landing-text">', f'<div class="landing-text" style="{style}">')
    else:
        html = HTML.replace('<body>', f'<body><section style="{style}">').replace('</body>', '</section></body>')
    assert imported(html).published_at is None


@pytest.mark.parametrize('style', HIDDEN_STYLES)
@pytest.mark.parametrize('where', ['note', 'parent'])
def test_hidden_conflicting_timestamp_does_not_override_visible_fields(style, where):
    hidden = '<p class="note">24.10.2026 14:30:00</p>'
    if where == 'note':
        hidden = hidden.replace('<p ', f'<p style="{style}" ')
        html = HTML.replace(NOTE, hidden + NOTE)
    else:
        hidden = f'<div class="landing-text" style="{style}">{hidden}</div>'
        html = HTML.replace('<div class="landing-text">', hidden + '<div class="landing-text">')
    assert imported(html).published_at.isoformat() == EXPECTED
    assert imported(with_meta('2026-10-23T13:30:00+03:00', html)).published_at.isoformat() == EXPECTED


@pytest.mark.parametrize('style', [
    'display:block', 'visibility:visible', 'display:none extra', 'visibility:hidden extra',
    '--display:none', 'x-display:none', 'display = none',
    "content:';display:none;visibility:hidden;'", '/* display:none; visibility:hidden */',
    'background:url(data:example;display:none); color:red',
    'display:none;display:block', 'visibility:hidden;visibility:visible',
    'display:block!important;display:none',
])
def test_visible_or_invalid_css_does_not_hide_timestamp(style):
    html = HTML.replace(NOTE, NOTE.replace('<p ', f'<p style="{style}" '))
    assert imported(html).published_at.isoformat() == EXPECTED


@pytest.mark.parametrize('style', [
    'display:none!important;display:block', 'display:block;display:none',
    'visibility:hidden!important;visibility:visible', 'display:none;display:invalid',
])
def test_effective_hidden_declaration_keeps_timestamp_unknown(style):
    assert imported(HTML.replace(NOTE, NOTE.replace('<p ', f'<p style="{style}" '))).published_at is None


def test_arbitrary_css_classes_are_not_treated_as_visibility_rules():
    assert imported(HTML.replace('class="note"', 'class="note hidden d-none invisible"')).published_at.isoformat() == EXPECTED


@pytest.mark.parametrize('style', ['display:none', 'visibility:hidden'])
def test_inline_hidden_header_day_is_not_corroboration(style):
    html = HTML.replace('class="col-md-6 col-12 news-info-line_date"',
                        f'class="col-md-6 col-12 news-info-line_date" style="{style}"')
    assert imported(html).published_at is None


def test_cbr_publication_field_correlated_with_header_uses_moscow_and_normalizes_utc():
    news = imported()
    assert news.published_at.isoformat() == EXPECTED
    assert news.published_at != news.fetched_at
    assert news.source_url == URL


@pytest.mark.parametrize('raw,expected', [
    ('2026-10-23T13:30:00+03:00', EXPECTED),
    ('2026-10-23T10:30:00Z', EXPECTED),
    ('2026-10-23T05:30:00-05:00', EXPECTED),
    ('Fri, 23 Oct 2026 13:30:00 +0300', EXPECTED),
])
def test_existing_zoned_metadata_still_works_on_other_cbr_page(raw, expected):
    news = imported(with_meta(raw), url='https://cbr.ru/press/event/?id=synthetic')
    assert news.published_at.isoformat() == expected


@pytest.mark.parametrize('raw', ['', 'broken', '2026-02-31T13:30:00+03:00',
                                  '2026-10-23T13:30:00', '2026-10-23'])
def test_invalid_or_unzoned_explicit_metadata_is_not_repaired(raw):
    assert imported(with_meta(raw)).published_at is None


@pytest.mark.parametrize('stamp', ['31.02.2026 13:30:00', '23.10.2026 25:00:00',
    '23.10.2026', '23.10.2026 13:30', '23.10.2026 13:30:00 extra', 'not a date'])
def test_bad_cbr_field_does_not_extract_a_date_prefix(stamp):
    assert imported(HTML.replace('23.10.2026 13:30:00', stamp)).published_at is None


def test_absent_date_ignores_prose_url_comment_link_and_footer_dates():
    html = HTML.replace('<p class="note">23.10.2026 13:30:00</p>', '')
    assert imported(html, url=URL+'&date=2026-10-23T13:30:00+03:00').published_at is None


@pytest.mark.parametrize('field', [
    '<p>23.10.2026 13:30:00</p>',
    '<div class="note">23.10.2026 13:30:00</div>',
    '<div><p class="note">23.10.2026 13:30:00</p></div>',
    '<p class="note"><a href="/">23.10.2026 13:30:00</a></p>',
    '<script><p class="note">23.10.2026 13:30:00</p></script>',
    '<nav><p class="note">23.10.2026 13:30:00</p></nav>',
    '<template><p class="note">23.10.2026 13:30:00</p></template>',
    '<p class="note" hidden>23.10.2026 13:30:00</p>',
    '<p class="note" aria-hidden="true">23.10.2026 13:30:00</p>',
])
def test_untrusted_or_wrongly_scoped_fields_are_not_publication_timestamps(field):
    assert imported(HTML.replace('<p class="note">23.10.2026 13:30:00</p>', field)).published_at is None


@pytest.mark.parametrize('day', ['', 'not a date', '31 февраля 2026 года'])
def test_header_day_is_required_for_naive_cbr_stamp(day):
    assert imported(HTML.replace('23 октября 2026 года', day)).published_at is None


def test_header_and_footer_disagree_is_ambiguous():
    assert imported(HTML.replace('23 октября 2026 года', '24 октября 2026 года')).published_at is None


def test_multiple_distinct_note_timestamps_are_ambiguous():
    html=HTML.replace('<p class="note">23.10.2026 13:30:00</p>',
        '<p class="note">23.10.2026 13:30:00</p><p class="note">23.10.2026 14:30:00</p>')
    assert imported(html).published_at is None
    assert imported(with_meta('2026-10-23T13:30:00+03:00', html)).published_at is None


def test_duplicate_equivalent_metadata_and_fields_are_not_ambiguous():
    html = with_meta('2026-10-23T10:30:00Z', with_meta('2026-10-23T13:30:00+03:00'))
    html = html.replace('<p class="note">23.10.2026 13:30:00</p>',
                        '<p class="note">23.10.2026 13:30:00</p>'*2)
    assert imported(html).published_at.isoformat() == EXPECTED


def test_multiple_conflicting_metadata_is_not_last_value_wins():
    html = with_meta('2026-10-24T13:30:00+03:00', with_meta('2026-10-23T13:30:00+03:00'))
    assert imported(html).published_at is None


def test_metadata_and_trusted_cbr_stamp_disagree_is_ambiguous():
    assert imported(with_meta('2026-10-23T14:30:00+03:00')).published_at is None


def test_plain_cbr_stamp_not_used_on_unverified_page_templates():
    assert imported(url='https://www.cbr.ru/press/event/?id=synthetic').published_at is None


def test_malformed_cbr_fallback_does_not_break_valid_zoned_metadata():
    html=HTML.replace('23.10.2026 13:30:00','not a timestamp')
    assert imported(with_meta('2026-10-23T13:30:00+03:00', html)).published_at.isoformat()==EXPECTED


def test_historical_ambiguous_wall_time_stays_unknown():
    html=HTML.replace('23 октября 2026 года','31 октября 2010 года').replace('23.10.2026 13:30:00','31.10.2010 02:30:00')
    assert imported(html).published_at is None


def test_http_import_new_runtime_returns_date_and_repeat_does_not_duplicate(import_api, site):
    client, app = import_api
    site.reply = lambda target: FakeResponse(body=HTML.encode())
    first=client.post('/api/v1/news/import',json={'url':URL},headers=HEADER)
    assert first.status_code==201
    assert first.json()['published_at']=='2026-10-23T10:30:00Z'
    # A changed source field is not permission to replace an existing record.
    site.reply = lambda target: FakeResponse(body=HTML.replace('13:30:00','14:45:00').encode())
    repeated=client.post('/api/v1/news/import',json={'url':URL},headers=HEADER)
    assert repeated.status_code==200 and repeated.json()==first.json()
    assert len(app.state.news_repository.snapshot()[1])==1


def test_old_missing_date_is_not_backfilled_on_repeat_import(import_api, site):
    client, app=import_api
    without=HTML.replace('<p class="note">23.10.2026 13:30:00</p>','')
    site.reply=lambda target:FakeResponse(body=without.encode())
    first=client.post('/api/v1/news/import',json={'url':URL},headers=HEADER)
    assert first.status_code==201 and first.json()['published_at'] is None
    site.reply=lambda target:FakeResponse(body=HTML.encode())
    repeated=client.post('/api/v1/news/import',json={'url':URL},headers=HEADER)
    assert repeated.status_code==200 and repeated.json()==first.json()
    assert len(app.state.news_repository.snapshot()[1])==1


def test_missing_iana_zone_data_preserves_unknown_instead_of_guessing(monkeypatch):
    from zoneinfo import ZoneInfoNotFoundError
    from app.modules.news import publication_date
    def unavailable(name):
        raise ZoneInfoNotFoundError(name)
    monkeypatch.setattr(publication_date, 'ZoneInfo', unavailable)
    assert imported().published_at is None
    assert imported(with_meta('2026-10-23T13:30:00+03:00')).published_at.isoformat() == EXPECTED


def test_two_header_days_are_ambiguous():
    html=HTML.replace('<div class="news-info-line row news-info-line__dark">',
        '<div class="news-info-line"><div class="news-info-line_date">24 октября 2026 года</div></div>'
        '<div class="news-info-line row news-info-line__dark">')
    assert imported(html).published_at is None
