"""Pure adaptation to the team's existing NewsItem (no alternate public DTO)."""

import hashlib

from app.contracts.news import NewsItem

from .collector import clean_html, normalize_date, normalize_url
from .mapping import extract_topics, normalize_text


def to_news_item(article):
    url = normalize_url(article['url'], article.get('feed_url', ''))
    title = clean_html(article['title'])
    summary = clean_html(article.get('summary') or '') or None
    # Only available text is stored. Missing full text stays empty; a feed
    # description is not presented as an extracted full article.
    body = clean_html(article.get('body_text') or '')
    fetched = normalize_date(article.get('fetched_at'))
    if not url or not title or fetched is None:
        raise ValueError('A title, HTTP(S) URL and timezone-aware fetched_at are required')
    fingerprint = hashlib.sha256(normalize_text(
        title + '\n' + (body or summary or '')).encode('utf-8')).hexdigest()
    return NewsItem(
        news_id='news_' + hashlib.sha256(url.encode('utf-8')).hexdigest(),
        title=title, body_text=body, source_url=url,
        source_name=article.get('source') or None,
        published_at=normalize_date(article.get('published_at')),
        fetched_at=fetched, summary=summary,
        topics=extract_topics(title + '\n' + (body or summary or '')),
        content_fingerprint=fingerprint,
    )


def adapt_unique(articles):
    """First-seen URL/fingerprint wins; callers must persist the result as-is.

    The runtime owner applies these same identities transactionally. RSS's local
    archive is intentionally not the application's runtime database.
    """
    urls, fingerprints, result = set(), set(), []
    for article in articles:
        item = to_news_item(article)
        if item.source_url in urls or item.content_fingerprint in fingerprints:
            continue
        urls.add(item.source_url)
        fingerprints.add(item.content_fingerprint)
        result.append(item)
    return result
