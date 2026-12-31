"""Publication fields only; never infer a date from article prose or the URL."""

from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from html.parser import HTMLParser
import re
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .collector import normalize_date

_VOID = frozenset('area base br col embed hr img input link meta param source track wbr'.split())
_UNTRUSTED = frozenset('a aside blockquote footer nav script style template'.split())
_MONTHS = 'января февраля марта апреля мая июня июля августа сентября октября ноября декабря'.split()
_NOTE = re.compile(r'\d{2}\.\d{2}\.\d{4} \d{2}:\d{2}:\d{2}')
_DAY = re.compile(r'(\d{1,2}) (' + '|'.join(_MONTHS) + r') (\d{4}) года')
_CSS_VISIBILITY = re.compile(
    r'[ \t\n\r\f]*(display|visibility)[ \t\n\r\f]*:[ \t\n\r\f]*'
    r'([a-z-]+)[ \t\n\r\f]*(![ \t\n\r\f]*important)?[ \t\n\r\f]*', re.I | re.ASCII)
_DISPLAY_VALUES = frozenset(('none contents block inline inline-block flow-root flex inline-flex '
    'grid inline-grid table inline-table table-row-group table-header-group table-footer-group '
    'table-row table-cell table-column-group table-column table-caption list-item').split())


def _css_declarations(style):
    """Split top-level declarations, preserving strings/blocks and removing comments.

    A semicolon inside a quoted value or url() is not a declaration boundary.
    Malformed/unterminated components cannot manufacture a hidden declaration.
    """
    parts, blocks = [], []
    quote = None
    index = 0
    while index < len(style):
        char = style[index]
        if char == '\\':
            parts.append(style[index:index + 2])
            index += 2
            continue
        if quote:
            parts.append(char)
            if char == quote:
                quote = None
        elif style.startswith('/*', index):
            end = style.find('*/', index + 2)
            if end == -1:
                return
            parts.append(' ')
            index = end + 2
            continue
        elif char in ('"', "'"):
            quote = char
            parts.append(char)
        elif char in '([{':
            blocks.append({'(': ')', '[': ']', '{': '}'}[char])
            parts.append(char)
        elif char in ')]}':
            if not blocks or blocks.pop() != char:
                return
            parts.append(char)
        elif char == ';' and not blocks:
            yield ''.join(parts)
            parts = []
        else:
            parts.append(char)
        index += 1
    if not quote and not blocks:
        yield ''.join(parts)


def _inline_hidden(style):
    """Recognize literal visibility declarations only, never infer class styles.

    For supported values, inline order and !important determine the winner.
    Stylesheets, variables and computed layout are deliberately not evaluated.
    """
    effective = {}
    for declaration in _css_declarations(style or ''):
        match = _CSS_VISIBILITY.fullmatch(declaration)
        if not match:
            continue
        name, value, priority = match.groups()
        name, value = name.lower(), value.lower()
        allowed = _DISPLAY_VALUES if name == 'display' else {'visible', 'hidden', 'collapse'}
        if value not in allowed:
            continue
        important = bool(priority)
        if name not in effective or important or not effective[name][1]:
            effective[name] = (value, important)
    return (effective.get('display', (None,))[0] == 'none'
            or effective.get('visibility', (None,))[0] == 'hidden')


@dataclass
class _Frame:
    tag: str
    classes: frozenset[str]
    ignored: bool
    kind: str | None = None
    parts: list[str] = field(default_factory=list)
    blocked: bool = False


class _PublicationFields(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack = []
        self.metadata = []
        self.notes = []
        self.days = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        classes = frozenset((attrs.get('class') or '').split())
        ignored = (tag in _UNTRUSTED or 'hidden' in attrs
                   or attrs.get('aria-hidden') == 'true'
                   or _inline_hidden(attrs.get('style'))
                   or any(frame.ignored for frame in self.stack))
        if ignored:
            for frame in self.stack:
                if frame.kind:
                    frame.blocked = True
        if tag == 'meta' and not ignored:
            if (attrs.get('property') or attrs.get('name')) == 'article:published_time':
                self.metadata.append(attrs.get('content'))
        parent = self.stack[-1] if self.stack else None
        kind = None
        if not ignored and parent is not None:
            if (tag == 'p' and 'note' in classes and parent.tag == 'div'
                    and 'landing-text' in parent.classes):
                kind = 'note'
            elif (tag == 'div' and 'news-info-line_date' in classes
                  and 'news-info-line' in parent.classes):
                kind = 'day'
        if tag not in _VOID:
            self.stack.append(_Frame(tag, classes, ignored, kind))

    def handle_endtag(self, tag):
        for index in range(len(self.stack) - 1, -1, -1):
            if self.stack[index].tag == tag:
                for frame in self.stack[index:]:
                    if frame.kind and not frame.blocked:
                        value = ' '.join(''.join(frame.parts).split())
                        (self.notes if frame.kind == 'note' else self.days).append(value)
                del self.stack[index:]
                break

    def handle_data(self, data):
        if not any(frame.ignored for frame in self.stack):
            for frame in self.stack:
                if frame.kind:
                    frame.parts.append(data)


def _header_day(value):
    match = _DAY.fullmatch(value.casefold())
    if not match:
        return None
    day, month, year = match.groups()
    try:
        return date(int(year), _MONTHS.index(month) + 1, int(day))
    except ValueError:
        return None


def _cbr_stamp(fields):
    """Return (UTC instant, conflict). Unknown/malformed fields stay unknown.

    Only /press/PR/ uses this fallback. CBR's publisher clock is Moscow:
    https://www.cbr.ru/dkp/cal_mp/ explicitly labels press release times MSK;
    the official /rss/RssPress entry for 23102026_133000key.htm independently
    supplies Fri, 23 Oct 2026 13:30:00 +0300 for the matching HTML stamp.
    The header day must corroborate the dedicated stamp. No extra HTTP fetch,
    fixed UTC offset for historical dates, or machine-local timezone is used.
    """
    days = {_header_day(value) for value in fields.days}
    if None in days or not days:
        return None, False
    if len(days) != 1:
        return None, True
    stamps = set()
    for value in fields.notes:
        # A normal prose note is not a timestamp. A damaged timestamp is not
        # repaired or partially extracted, even if its prefix looks like a date.
        if not _NOTE.fullmatch(value):
            if re.match(r'\d{1,2}\.\d{1,2}\.\d{4}', value):
                return None, False
            continue
        try:
            stamps.add(datetime.strptime(value, '%d.%m.%Y %H:%M:%S'))
        except ValueError:
            return None, False
    if not stamps:
        return None, False
    if len(stamps) != 1:
        return None, True
    stamp = stamps.pop()
    if stamp.date() != next(iter(days)):
        return None, True
    try:
        zone = ZoneInfo('Europe/Moscow')
    except ZoneInfoNotFoundError:
        return None, False  # Do not guess an offset when IANA data is unavailable.
    local = stamp.replace(tzinfo=zone)
    # Historical clock transitions can make a naive wall time ambiguous or
    # nonexistent. Such a field cannot establish one reliable publication time.
    if (local.utcoffset() != stamp.replace(tzinfo=zone, fold=1).utcoffset()
            or local.astimezone(timezone.utc).astimezone(zone).replace(tzinfo=None) != stamp):
        return None, False
    return local.astimezone(timezone.utc).isoformat(timespec='seconds'), False


def extract_publication_date(html, url):
    """Keep zoned metadata; add a narrow, corroborated CBR press-page fallback."""
    fields = _PublicationFields()
    fields.feed(html)
    fields.close()
    metadata = [normalize_date(value) for value in fields.metadata]
    if metadata and (None in metadata or len(set(metadata)) != 1):
        return None
    primary = metadata[0] if metadata else None
    parsed = urlsplit(url)
    if (parsed.hostname not in ('cbr.ru', 'www.cbr.ru')
            or parsed.path.casefold().rstrip('/') != '/press/pr'):
        return primary
    fallback, conflict = _cbr_stamp(fields)
    if conflict or (primary is not None and fallback is not None and primary != fallback):
        return None
    return primary or fallback
