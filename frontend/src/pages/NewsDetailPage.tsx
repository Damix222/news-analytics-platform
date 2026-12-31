import { Link, useLocation, useParams } from 'react-router-dom';
import { ApiError, api } from '../api';
import type { RankedNews } from '../api/types';
import { AnalysisPanel } from '../components/AnalysisPanel';
import { Icon } from '../components/Icon';
import { SourceDrawerProvider } from '../components/SourceDrawer';
import { ReasonsLine, RelevanceBadge, RelevanceReasons, SourceLink, TopicChips } from '../components/NewsParts';
import { ErrorState, LoadingState } from '../components/States';
import { useApi } from '../hooks/useApi';
import { config } from '../config';
import { formatDateTime } from '../format';

type Lookup = { ranked: RankedNews | null };

/**
 * Ranking reasons for a direct link, a reload in a new tab or another role: GET /news/{id}/ranking
 * returns the same row as the feed. 404 means the article is not in the company feed.
 */
async function fetchRanking(companyId: string, newsId: string, signal: AbortSignal): Promise<Lookup> {
  try {
    const ranked = await api.getNewsRanking(newsId, { company_id: companyId }, signal);
    // Never show a row that belongs to another article or company.
    return { ranked: ranked.news.news_id === newsId && ranked.company_id === companyId ? ranked : null };
  } catch (error) {
    if (error instanceof ApiError && error.status === 404) return { ranked: null };
    throw error;
  }
}

/** P0 steps 4–5: the article and its AI analysis. */
export function NewsDetailPage() {
  const { companyId = '', newsId = '' } = useParams();
  const location = useLocation();
  // Ranking reasons exist only in the feed response; reuse them when we came from the feed.
  const fromFeed = (location.state as { ranked?: RankedNews } | null)?.ranked;

  const { state, retry } = useApi(
    async (signal) => {
      const actor = await api.getMe(signal);
      // The article itself does not depend on the role: reuse it from the feed and call
      // GET /news/{id} only for a direct link or a reload (no history state).
      const feedNews = fromFeed?.news.news_id === newsId && fromFeed.company_id === companyId ? fromFeed.news : null;
      const [company, news] = await Promise.all([
        api.getCompany(companyId, signal),
        feedNews ?? api.getNews(newsId, signal),
      ]);
      return { actor, company, news };
    },
    [companyId, newsId],
  );

  // History state survives role switches and back/forward: reuse reasons only if they were
  // ranked for this company, this article and the role the server reports now.
  const fromHistory =
    state.status === 'success' &&
    fromFeed &&
    fromFeed.news.news_id === newsId &&
    fromFeed.company_id === companyId &&
    fromFeed.role === state.data.actor.role
      ? fromFeed
      : null;
  const role = state.status === 'success' ? state.data.actor.role : null;
  const needLookup = role !== null && !fromHistory;
  const { state: lookup, retry: retryLookup } = useApi<Lookup | null>(
    (signal) => (needLookup ? fetchRanking(companyId, newsId, signal) : Promise.resolve(null)),
    [companyId, newsId, role, needLookup],
  );
  const ranked =
    fromHistory ??
    (lookup.status === 'success' && lookup.data?.ranked?.role === role ? lookup.data.ranked : null);

  const feedUrl = `/companies/${encodeURIComponent(companyId)}`;
  return (
    <section className="page">
      <Link to={feedUrl} className="back-link">
        <Icon name="arrowLeft" size={16} />
        К ленте компании
      </Link>
      {state.status === 'loading' && <LoadingState />}
      {state.status === 'error' && <ErrorState error={state.error} onRetry={retry} />}
      {state.status === 'success' && (
        <SourceDrawerProvider company={state.data.company} news={[state.data.news]}>
          <article className="news-detail">
            <div className="news-card__tags">
              {ranked && <RelevanceBadge level={ranked.relevance_level} />}
              <TopicChips topics={state.data.news.topics} />
            </div>
            <h1 className="page__title">{state.data.news.title}</h1>
            <p className="news-card__meta">
              {state.data.news.source_name ?? 'Источник не указан'} · опубликовано{' '}
              {formatDateTime(state.data.news.published_at)} · получено {formatDateTime(state.data.news.fetched_at)}
            </p>
            <SourceLink url={state.data.news.source_url} />

            {state.data.news.summary && (
              <section className="panel">
                <h2 className="panel__title">Кратко</h2>
                <p>{state.data.news.summary}</p>
              </section>
            )}

            <section className="panel" aria-labelledby="why-in-feed-title">
              <h2 className="panel__title" id="why-in-feed-title">
                Почему новость в ленте компании «{state.data.company.display_name}»
              </h2>
              <p className="muted">
                Подбор по правилам ленты: совпадения темы новости с профилем компании и вашей ролью. Это не вывод
                AI: что событие значит для компании, показывает анализ ниже.
              </p>
              {ranked ? (
                <>
                  <ReasonsLine item={ranked} />
                  <RelevanceReasons item={ranked} />
                </>
              ) : lookup.status === 'error' ? (
                <ErrorState error={lookup.error} onRetry={retryLookup} />
              ) : lookup.status === 'success' && lookup.data ? (
                <p className="muted">
                  Этой новости нет в текущей ленте компании, поэтому причин подбора по правилам нет.
                </p>
              ) : (
                <LoadingState label="Проверяем, почему новость в ленте…" />
              )}
              <p className="muted">
                <Link to={`${feedUrl}/graph`}>Финансовые связи компании →</Link> Связи отражают наблюдаемые платежи, а
                не поставки, зависимость или ущерб.
              </p>
            </section>

            <AnalysisPanel key={`${companyId}/${newsId}`} companyId={companyId} newsId={newsId} mode={config.mode} />

            <section className="panel">
              <h2 className="panel__title">Текст публикации</h2>
              {state.data.news.body_text.trim() ? (
                <p className="news-detail__body">{state.data.news.body_text}</p>
              ) : (
                <p className="muted">Полный текст недоступен — откройте первоисточник.</p>
              )}
            </section>
          </article>
        </SourceDrawerProvider>
      )}
    </section>
  );
}
