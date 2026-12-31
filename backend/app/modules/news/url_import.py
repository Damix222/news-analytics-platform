"""Bounded HTTPS article import for explicitly permitted Bank of Russia hosts."""

from html.parser import HTMLParser
from urllib.parse import urlsplit

from .collector import clean_html, normalize_url, utc_now
from .http_client import ForbiddenURL, PinnedHTTPS, fetch_public, validate_target
from .service import to_news_item
from .publication_date import extract_publication_date

ARTICLE_HOSTS = frozenset({'cbr.ru', 'www.cbr.ru'})


class ArticleHTML(HTMLParser):
    """Conservative extraction: article or the CBR landing-text container."""
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.title, self.heading, self.paragraphs, self.meta = [], [], [], {}
        self.in_title = False
        self.hidden = 0
        self.stack = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag not in ('area', 'base', 'br', 'col', 'embed', 'hr', 'img', 'input',
                       'link', 'meta', 'param', 'source', 'track', 'wbr'):
            self.stack.append((tag, tag == 'article' or
                               (tag == 'div' and 'landing-text' in (attrs.get('class') or '').split())))
        if tag == 'meta':
            self.meta[attrs.get('property') or attrs.get('name')] = attrs.get('content', '')
        if tag in ('script', 'style', 'nav'):
            self.hidden += 1
        if tag == 'title':
            self.in_title = True

    def handle_endtag(self, tag):
        for index in range(len(self.stack) - 1, -1, -1):
            if self.stack[index][0] == tag:
                del self.stack[index:]
                break
        if tag in ('script', 'style', 'nav') and self.hidden:
            self.hidden -= 1
        if tag == 'title':
            self.in_title = False

    def handle_data(self, data):
        if not self.hidden:
            if self.in_title:
                self.title.append(data)
            if any(tag == 'h1' for tag, _ in self.stack):
                self.heading.append(data)
            if any(content for _, content in self.stack):
                self.paragraphs.append(data)


def import_url(url, *, fetcher=fetch_public):
    data, metadata = fetcher(url, ARTICLE_HOSTS)
    final_url = metadata['final_url']
    # Revalidate syntax/policy even for injected transports; production transport
    # also checks DNS and pins each connection before following redirects.
    if urlsplit(final_url).hostname not in ARTICLE_HOSTS:
        raise ForbiddenURL('Redirected outside the permitted source')
    if 'text/html' not in metadata['content_type'].lower():
        raise ValueError('Expected an HTML article')
    parser = ArticleHTML()
    html = data.decode('utf-8-sig', errors='strict')
    parser.feed(html)
    title = clean_html(parser.meta.get('og:title') or ' '.join(parser.heading) or ' '.join(parser.title))
    summary = clean_html(parser.meta.get('description') or parser.meta.get('og:description'))
    body = clean_html(' '.join(parser.paragraphs))
    if not title or not body:
        raise ValueError('No substantive article body could be extracted')
    return to_news_item(dict(
        title=title, url=normalize_url(final_url, url), source='Банк России',
        summary=summary[:600], body_text=body,
        published_at=extract_publication_date(html, final_url),
        fetched_at=utc_now(),
    ))
