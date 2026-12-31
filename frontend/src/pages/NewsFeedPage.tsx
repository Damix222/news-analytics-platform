import { useCallback, useEffect, useState } from 'react';
import { Link, useParams } from 'react-router-dom';
import { api } from '../api';
import { ROLE_LABELS } from '../api/dictionaries';
import type { CompanyProfile, RankedNews, RelevanceLevel } from '../api/types';
import { CompanyHeader } from '../components/CompanyHeader';
import { Icon } from '../components/Icon';
import { TopicArt } from '../components/TopicArt';
import { NewsImport } from '../components/NewsImport';
import { DOMINO_PATH } from '../components/Layout';
import { ReasonsLine, RelevanceBadge, RelevanceReasons, SourceLink, TopicChips } from '../components/NewsParts';
import { SourceDrawerProvider } from '../components/SourceDrawer';
import { EmptyState, ErrorState, LoadingState } from '../components/States';
import { useApi } from '../hooks/useApi';
import { excerpt, formatDateTime } from '../format';

export const NEWS_PAGE_SIZE = 10;

/** P0 step 3: personalised feed of the selected company for the current role. */
export function NewsFeedPage() {
  const { companyId = '' } = useParams();
  const { state, retry } = useApi(
    async (signal) => {
      const actor = await api.getMe(signal);
      const company = await api.getCompany(companyId, signal);
      return { actor, company };
    },
    [companyId],
  );

  return (
    <section className="page">
      <Link to={DOMINO_PATH} className="back-link">
        <Icon name="arrowLeft" size={16} />
        Эффект Домино
      </Link>
      {state.status === 'loading' && <LoadingState />}
      {state.status === 'error' && <ErrorState error={state.error} onRetry={retry} />}
      {state.status === 'success' && (
        <>
          <CompanyHeader company={state.data.company} />
          <div className="section-bar">
            <div>
              <h2 className="section-bar__title">Новости для компании</h2>
              <p className="section-bar__meta">
                Лента для роли «{ROLE_LABELS[state.data.actor.role]}»: сверху то, что важнее для компании
              </p>
            </div>
            <Link to={`/companies/${encodeURIComponent(companyId)}/graph`} className="button button--secondary">
              <Icon name="graph" size={18} />
              Финансовые связи
            </Link>
          </div>
          <NewsFeed companyId={companyId} company={state.data.company} />
        </>
      )}
    </section>
  );
}

type FeedState =
  | { status: 'loading' }
  | { status: 'error'; error: unknown }
  | {
      status: 'ready';
      items: RankedNews[];
      total: number;
      rankingAsOf: string;
      more: 'idle' | 'loading' | { error: unknown };
    };

function NewsFeed({ companyId, company }: { companyId: string; company: CompanyProfile }) {
  const [state, setState] = useState<FeedState>({ status: 'loading' });
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    setState({ status: 'loading' });
    api.listNews({ company_id: companyId, limit: NEWS_PAGE_SIZE, offset: 0 }, controller.signal).then(
      (page) =>
        !controller.signal.aborted &&
        setState({
          status: 'ready',
          items: page.items,
          total: page.total,
          rankingAsOf: page.ranking_as_of,
          more: 'idle',
        }),
      (error: unknown) => !controller.signal.aborted && setState({ status: 'error', error }),
    );
    return () => controller.abort();
  }, [companyId, attempt]);

  const loadMore = useCallback(async () => {
    if (state.status !== 'ready' || state.more === 'loading') return;
    setState({ ...state, more: 'loading' });
    try {
      // The snapshot time from the first page keeps the order stable across pages.
      const page = await api.listNews({
        company_id: companyId,
        limit: NEWS_PAGE_SIZE,
        offset: state.items.length,
        ranking_as_of: state.rankingAsOf,
      });
      const known = new Set(state.items.map((i) => i.news.news_id));
      setState({
        ...state,
        items: [...state.items, ...page.items.filter((i) => !known.has(i.news.news_id))],
        total: page.total,
        more: 'idle',
      });
    } catch (error) {
      setState({ ...state, more: { error } });
    }
  }, [companyId, state]);

  const reload = useCallback(() => setAttempt((n) => n + 1), []);
  return (
    <>
      <NewsImport companyId={companyId} onImported={reload} />
      <NewsFeedBody state={state} companyId={companyId} company={company} onRetry={reload} loadMore={loadMore} />
    </>
  );
}

function NewsFeedBody({
  state,
  companyId,
  company,
  onRetry,
  loadMore,
}: {
  state: FeedState;
  companyId: string;
  company: CompanyProfile;
  onRetry: () => void;
  loadMore: () => void;
}) {
  if (state.status === 'loading') return <LoadingState label="Загружаем ленту…" />;
  if (state.status === 'error') return <ErrorState error={state.error} onRetry={onRetry} />;
  if (state.items.length === 0) {
    return (
      <EmptyState
        title="Новостей для компании пока нет"
        hint="Когда появятся публикации по темам, важным для компании, они будут здесь. Свою статью можно загрузить по ссылке выше и разобрать для компании."
      />
    );
  }

  const hasMore = state.items.length < state.total;
  return (
    <SourceDrawerProvider company={company} news={state.items.map((item) => item.news)}>
      {LEVEL_GROUPS.map(({ level, title, hint }) => {
        const items = state.items.filter((i) => i.relevance_level === level);
        if (items.length === 0) return null;
        return (
          <section key={level} className={`feed-group feed-group--${level}`} aria-label={title}>
            <header className="feed-group__header">
              <h3 className="feed-group__title">
                {title} <span className="feed-group__count">{items.length}</span>
              </h3>
              <p className="feed-group__hint">{hint}</p>
            </header>
            <ol className="news-list">
              {items.map((item, index) => (
                <li key={item.news.news_id}>
                  <NewsCard item={item} companyId={companyId} lead={level === 'high' && index === 0} />
                </li>
              ))}
            </ol>
          </section>
        );
      })}
      <p className="list-meta">
        Показано {state.items.length} из {state.total} · лента сформирована {formatDateTime(state.rankingAsOf)}
      </p>
      {typeof state.more === 'object' && <ErrorState error={state.more.error} />}
      {hasMore && (
        <button
          type="button"
          className="button button--secondary load-more"
          onClick={loadMore}
          disabled={state.more === 'loading'}
        >
          {state.more === 'loading' ? 'Загружаем…' : 'Показать ещё'}
        </button>
      )}
    </SourceDrawerProvider>
  );
}

function NewsCard({ item, companyId, lead = false }: { item: RankedNews; companyId: string; lead?: boolean }) {
  const { news } = item;
  const description = news.summary?.trim() || (news.body_text.trim() ? excerpt(news.body_text) : null);
  const newsUrl = `/companies/${encodeURIComponent(companyId)}/news/${encodeURIComponent(news.news_id)}`;
  return (
    <article className={lead ? 'news-card news-card--lead' : 'news-card'}>
      <TopicArt topics={news.topics} size={lead ? 'lg' : 'md'} />
      <div className="news-card__tags">
        <RelevanceBadge level={item.relevance_level} />
        <TopicChips topics={news.topics} />
      </div>
      <h2 className="news-card__title">
        <Link to={newsUrl} state={{ ranked: item }}>
          {news.title}
        </Link>
      </h2>
      <p className="news-card__meta">
        {news.source_name ?? 'Источник не указан'} · {formatDateTime(news.published_at)}
      </p>
      <p className="news-card__text">{description ?? 'Описание недоступно — откройте первоисточник.'}</p>
      <ReasonsLine item={item} />
      <div className="news-card__footer">
        <Link to={newsUrl} state={{ ranked: item }} className="news-card__action">
          Что это значит для компании
          <Icon name="chevronRight" size={16} />
        </Link>
        <SourceLink url={news.source_url} />
      </div>
      <RelevanceReasons item={item} />
    </article>
  );
}

/** The feed is already sorted by rank; grouping by level gives it readable sections. */
const LEVEL_GROUPS: { level: RelevanceLevel; title: string; hint: string }[] = [
  { level: 'high', title: 'Главное', hint: 'Больше всего совпадений с профилем компании и вашей ролью' },
  { level: 'medium', title: 'Стоит знать', hint: 'Есть совпадения с компанией или с темами вашей роли' },
  { level: 'low', title: 'Для общего фона', hint: 'Мало совпадений с профилем компании, полезно для картины рынка' },
];
