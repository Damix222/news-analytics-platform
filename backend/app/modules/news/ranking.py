"""ranker_v1, DATA_CONTRACTS §3.3. No LLM or fabricated business context."""

from datetime import datetime, timezone

from app.contracts.companies import CompanyProfile
from app.contracts.news import NewsItem, RankedNews, RelevanceReason

from .mapping import TOPIC_OKVED


def utc(value):
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError('Timezone-aware datetime required')
    return value.astimezone(timezone.utc)


def rank_one(news: NewsItem, company: CompanyProfile, role: str,
             ranking_as_of: datetime) -> RankedNews:
    if role not in ('ceo', 'cfo'):
        raise ValueError('role must be supplied by the server actor: ceo/cfo')
    snapshot = utc(ranking_as_of)
    if utc(news.fetched_at) > snapshot:
        raise ValueError('News was fetched after the ranking snapshot')
    topics = set(news.topics)
    reasons = []

    def add(feature, points, text, ref):
        reasons.append(RelevanceReason(feature=feature, points=points,
                                       explanation=text, source_ref=ref))

    code = company.okved_code
    if code and any(code == prefix or code.startswith(prefix + '.')
                    for topic in topics for prefix in TOPIC_OKVED.get(topic, ())):
        add('industry_match', 4, 'Тема новости связана с отраслью компании',
            f'company:{company.company_id}:MAINOKVED_CODE')
    if topics & {'interest_rates', 'credit_conditions'} and company.product_flags.loa is True:
        add('product_match', 3, 'Новость о ставках или кредитовании; в профиле компании отмечен кредитный продукт. Это не определяет размер долга или влияние события',
            f'company:{company.company_id}:CL_PRODUCT_LOA_MARK')
    priority = ({'interest_rates', 'credit_conditions', 'liquidity'} if role == 'cfo'
                else {'strategy', 'sector_outlook', 'regulation'})
    if topics & priority:
        add('role_priority', 2, 'Тема важна для финансового директора' if role == 'cfo' else 'Тема важна для генерального директора',
            f'news:{news.news_id}')
    if news.published_at is not None:
        age = (snapshot - utc(news.published_at)).total_seconds()
        if 0 <= age <= 30 * 86400:
            add('freshness', 2 if age <= 7 * 86400 else 1,
                'Опубликовано за последние 7 дней на момент формирования ленты' if age <= 7 * 86400 else 'Опубликовано от 7 до 30 дней назад на момент формирования ленты',
                f'news:{news.news_id}')
    # region_match/counterparty_match remain zero: no structured geography,
    # approved regional dictionary or proven real-name -> anonymous ID link.
    score = sum(reason.points for reason in reasons)
    return RankedNews(news=news, rank_score=score,
                      relevance_level='high' if score >= 6 else 'medium' if score >= 3 else 'low',
                      ranking_version='ranker_v1', relevance_reasons=reasons,
                      company_id=company.company_id, role=role)


def rank_news(items, company, role, ranking_as_of):
    snapshot = utc(ranking_as_of)
    items = list(items)
    if len({item.news_id for item in items}) != len(items):
        raise ValueError('news_id must be unique')
    result = [rank_one(item, company, role, snapshot) for item in items
              if utc(item.fetched_at) <= snapshot]

    def order(row):
        published = row.news.published_at
        valid = published is not None and utc(published) <= snapshot
        return (-row.rank_score, not valid,
                -utc(published).timestamp() if valid else 0,
                -utc(row.news.fetched_at).timestamp(), row.news.news_id.encode('utf-8'))

    return sorted(result, key=order)


def date_warnings(news, ranking_as_of):
    """Internal diagnostics, without extending the public NewsItem DTO."""
    if news.published_at is None:
        return ['missing_or_invalid_publication_date']
    if utc(news.published_at) > utc(ranking_as_of):
        return ['future_publication_date']
    return []
