import { useState } from 'react';
import { Link } from 'react-router-dom';
import { api } from '../api';
import { ROLE_LABELS, clientTypeLabel, topicLabel } from '../api/dictionaries';
import type { CompanyProfile, NewsItem, RankedNews, RelevanceLevel } from '../api/types';
import { CompanyAvatar } from '../components/CompanyAvatar';
import { Icon } from '../components/Icon';
import { ReasonsLine, RelevanceBadge } from '../components/NewsParts';
import { EmptyState, ErrorState, LoadingState } from '../components/States';
import { TopicArt } from '../components/TopicArt';
import { excerpt, formatDateTime } from '../format';
import { useApi } from '../hooks/useApi';

/** News taken from each company's feed; the feed of every listed company is loaded. */
export const OVERVIEW_NEWS_PER_COMPANY = 10;
/** Events shown at once: the page stays short, the rest opens on request. */
export const OVERVIEW_PAGE = 6;

const LEVEL_ORDER: Record<RelevanceLevel, number> = { high: 0, medium: 1, low: 2 };

/** One article and every loaded company feed it appears in, the most relevant first. */
export interface OverviewEvent {
  news: NewsItem;
  entries: { company: CompanyProfile; ranked: RankedNews }[];
}

/** Merges per-company feeds by news_id; order: best level, then rank, then newest. Nothing is recomputed. */
export function mergeFeeds(feeds: { company: CompanyProfile; items: RankedNews[] }[]): OverviewEvent[] {
  const byId = new Map<string, OverviewEvent>();
  for (const { company, items } of feeds) {
    for (const ranked of items) {
      const event = byId.get(ranked.news.news_id) ?? { news: ranked.news, entries: [] };
      event.entries.push({ company, ranked });
      byId.set(ranked.news.news_id, event);
    }
  }
  const best = (e: OverviewEvent) => e.entries[0]!.ranked;
  for (const event of byId.values()) {
    event.entries.sort(
      (a, b) =>
        LEVEL_ORDER[a.ranked.relevance_level] - LEVEL_ORDER[b.ranked.relevance_level] ||
        b.ranked.rank_score - a.ranked.rank_score,
    );
  }
  return [...byId.values()].sort(
    (a, b) =>
      LEVEL_ORDER[best(a).relevance_level] - LEVEL_ORDER[best(b).relevance_level] ||
      best(b).rank_score - best(a).rank_score ||
      (b.news.published_at ?? '').localeCompare(a.news.published_at ?? ''),
  );
}

/** «Синтетическая компания U_10101 · Розничная торговля» → «U_10101»: tabs need a short name. */
export function shortCompanyName(name: string): string {
  const head = name.split(' · ')[0]!.trim();
  const rest = head.replace(/^(синтетическая\s+)?компания\s+/i, '').trim();
  return rest || head;
}

/** «1 компании», «2 компаниям», «5 компаниям»: the dative after «по». */
function companiesLabel(count: number): string {
  const n = count % 100;
  return `${count} ${n % 10 === 1 && n !== 11 ? 'компании' : 'компаниям'}`;
}

/** «1 событие», «2 события», «5 событий». */
function eventsLabel(count: number): string {
  const n = count % 100;
  const last = n % 10;
  const word = n > 10 && n < 20 ? 'событий' : last === 1 ? 'событие' : last >= 2 && last <= 4 ? 'события' : 'событий';
  return `${count} ${word}`;
}

const newsUrl = (companyId: string, newsId: string) =>
  `/companies/${encodeURIComponent(companyId)}/news/${encodeURIComponent(newsId)}`;

type Filter = { kind: 'all' } | { kind: 'high' } | { kind: 'topic'; topic: string };

/** Entry of the Domino section: all available companies' feeds as one list, for the current role. */
export function DominoHomePage() {
  // Same default as the backend: large_only=true.
  const [largeOnly, setLargeOnly] = useState(true);
  const { state, retry } = useApi(
    async (signal) => {
      const actor = await api.getMe(signal);
      const companies = await api.listCompanies({ limit: 20, offset: 0, large_only: largeOnly }, signal);
      // Every listed company, so the merged feed covers exactly the companies shown beside it.
      // One feed failing must not hide the others.
      const shown = companies.items;
      const results = await Promise.allSettled(
        shown.map((c) =>
          api.listNews({ company_id: c.company_id, limit: OVERVIEW_NEWS_PER_COMPANY, offset: 0 }, signal),
        ),
      );
      const feeds = shown.map((company, i) => {
        const result = results[i]!;
        return result.status === 'fulfilled'
          ? { company, items: result.value.items, rankingAsOf: result.value.ranking_as_of, failed: false }
          : { company, items: [] as RankedNews[], rankingAsOf: null, failed: true };
      });
      return { actor, companies, feeds };
    },
    [largeOnly],
  );

  return (
    <section className="page domino-home">
      <header className="domino-home__header">
        <span className="domino-home__mark" aria-hidden="true">
          <Icon name="domino" size={30} />
        </span>
        <div>
          <h1 className="page__title">Эффект Домино</h1>
          <p className="page__lead">События рынка в контексте ваших компаний</p>
        </div>
        {state.status === 'success' && (
          <div className="domino-home__badges">
            <span className="pill pill--neutral">Роль: {ROLE_LABELS[state.data.actor.role]}</span>
            {/* The role is a demo choice, not a login; where the data came from the client cannot tell. */}
            <span className="pill pill--demo" title="Демо-роль вместо входа в банк, не настоящая авторизация">
              Демо-доступ
            </span>
          </div>
        )}
      </header>

      {state.status === 'loading' && <LoadingState />}
      {state.status === 'error' && <ErrorState error={state.error} onRetry={retry} />}
      {state.status === 'success' && (
        <Overview
          companies={state.data.companies.items}
          total={state.data.companies.total}
          feeds={state.data.feeds}
          largeOnly={largeOnly}
          onLargeOnly={setLargeOnly}
        />
      )}
    </section>
  );
}

interface OverviewProps {
  companies: CompanyProfile[];
  total: number;
  feeds: { company: CompanyProfile; items: RankedNews[]; rankingAsOf: string | null; failed: boolean }[];
  largeOnly: boolean;
  onLargeOnly: (value: boolean) => void;
}

function Overview({ companies, total, feeds, largeOnly, onLargeOnly }: OverviewProps) {
  const [companyId, setCompanyId] = useState<string | null>(null);
  const [filter, setFilter] = useState<Filter>({ kind: 'all' });
  const [shown, setShown] = useState(OVERVIEW_PAGE);
  const selectFilter = (next: Filter) => {
    setFilter(next);
    setShown(OVERVIEW_PAGE);
  };

  const toggle = (
    <label className="toggle">
      <input type="checkbox" checked={largeOnly} onChange={(e) => onLargeOnly(e.target.checked)} />
      Только с выручкой компании &gt;15 млрд ₽
    </label>
  );

  if (companies.length === 0) {
    return (
      <>
        <div className="toolbar">{toggle}</div>
        <EmptyState
          title="Нет доступных компаний"
          hint={largeOnly ? 'Ни у одной доступной компании нет отметки о выручке >15 млрд ₽.' : undefined}
        >
          {largeOnly && (
            <button type="button" className="button button--secondary" onClick={() => onLargeOnly(false)}>
              Показать все доступные компании
            </button>
          )}
        </EmptyState>
      </>
    );
  }

  const events = mergeFeeds(feeds);
  const forCompany = companyId
    ? events.filter((e) => e.entries.some((x) => x.company.company_id === companyId))
    : events;
  // The entry for the chosen company leads; otherwise the most relevant one.
  const lead = (e: OverviewEvent) => e.entries.find((x) => x.company.company_id === companyId) ?? e.entries[0]!;
  const level = (e: OverviewEvent) => lead(e).ranked.relevance_level;
  const topics = [...new Set(forCompany.flatMap((e) => e.news.topics))].sort((a, b) =>
    topicLabel(a).localeCompare(topicLabel(b), 'ru'),
  );
  const activeFilter = filter.kind === 'topic' && !topics.includes(filter.topic) ? { kind: 'all' as const } : filter;
  const visible = forCompany
    .filter((e) =>
      activeFilter.kind === 'all'
        ? true
        : activeFilter.kind === 'high'
          ? level(e) === 'high'
          : e.news.topics.includes(activeFilter.topic),
    )
    // Within a company tab the order is that company's own ranking, not the best one across companies.
    .sort(
      (a, b) =>
        LEVEL_ORDER[level(a)] - LEVEL_ORDER[level(b)] ||
        lead(b).ranked.rank_score - lead(a).ranked.rank_score ||
        (b.news.published_at ?? '').localeCompare(a.news.published_at ?? '') ||
        a.news.news_id.localeCompare(b.news.news_id),
    );
  const highCount = forCompany.filter((e) => level(e) === 'high').length;
  const failed = feeds.filter((f) => f.failed);
  const loaded = feeds.filter((f) => !f.failed);
  // Each feed carries its own ranking time: one time is claimed only when they agree to the minute,
  // otherwise the newest of them is named as such.
  const rankingTimes = loaded.map((f) => f.rankingAsOf).filter((t): t is string => t !== null);
  const shownTimes = [...new Set(rankingTimes.map(formatDateTime))];
  const rankingNote =
    shownTimes.length === 1
      ? `лента на ${shownTimes[0]}`
      : shownTimes.length > 1
        ? `самая свежая лента на ${formatDateTime(rankingTimes.reduce((a, b) => (Date.parse(b) > Date.parse(a) ? b : a)))}`
        : null;

  return (
    <>
      <div className="domino-home__toolbar">
        <div className="segmented" role="group" aria-label="Компания">
          <button
            type="button"
            className={companyId === null ? 'segmented__item is-active' : 'segmented__item'}
            aria-pressed={companyId === null}
            onClick={() => {
              setCompanyId(null);
              setShown(OVERVIEW_PAGE);
            }}
          >
            Все компании
          </button>
          {feeds.map(({ company }) => (
            <button
              key={company.company_id}
              type="button"
              className={companyId === company.company_id ? 'segmented__item is-active' : 'segmented__item'}
              aria-pressed={companyId === company.company_id}
              title={company.display_name}
              onClick={() => {
                setCompanyId(company.company_id);
                setShown(OVERVIEW_PAGE);
              }}
            >
              {shortCompanyName(company.display_name)}
            </button>
          ))}
        </div>
        {toggle}
      </div>

      <div className="domino-home__grid">
        <section className="domino-feed" aria-labelledby="domino-feed-title">
          <header className="domino-feed__header">
            <h2 className="section-bar__title" id="domino-feed-title">
              Главное для ваших компаний
            </h2>
            <p className="section-bar__meta">
              {highCount > 0 ? `${eventsLabel(highCount)} высокой значимости` : 'Событий высокой значимости нет'}
              {` · по ${companiesLabel(loaded.length)}, до ${OVERVIEW_NEWS_PER_COMPANY} новостей у каждой`}
              {rankingNote && ` · ${rankingNote}`}
            </p>
          </header>

          {topics.length > 0 && (
            <div className="filter-chips" role="group" aria-label="Фильтр новостей">
              <FilterChip active={activeFilter.kind === 'all'} onClick={() => selectFilter({ kind: 'all' })}>
                Все
              </FilterChip>
              <FilterChip active={activeFilter.kind === 'high'} onClick={() => selectFilter({ kind: 'high' })}>
                Высокая значимость
              </FilterChip>
              {/* Topics go into one compact list: a chip per topic took several rows. */}
              <label className="topic-select">
                <span className="visually-hidden">Тема</span>
                <select
                  value={activeFilter.kind === 'topic' ? activeFilter.topic : ''}
                  onChange={(e) =>
                    selectFilter(e.target.value ? { kind: 'topic', topic: e.target.value } : { kind: 'all' })
                  }
                >
                  <option value="">Все темы</option>
                  {topics.map((topic) => (
                    <option key={topic} value={topic}>
                      {topicLabel(topic)}
                    </option>
                  ))}
                </select>
                <Icon name="chevronDown" size={16} />
              </label>
            </div>
          )}

          {failed.length > 0 && (
            <p className="notice" role="alert">
              Не удалось загрузить ленту: {failed.map((f) => f.company.display_name).join(', ')}. Остальные компании
              показаны.
            </p>
          )}

          {visible.length === 0 ? (
            <EmptyState
              title={forCompany.length === 0 ? 'Новостей для ваших компаний пока нет' : 'Под этот фильтр новостей нет'}
              hint={
                forCompany.length === 0
                  ? 'Когда появятся публикации по темам, важным для компаний, они будут здесь.'
                  : 'Выберите другой фильтр или «Все».'
              }
            />
          ) : (
            <ol className="event-list">
              {visible.slice(0, shown).map((event, index) => (
                <li key={event.news.news_id}>
                  <EventCard event={event} lead={lead(event)} featured={index === 0 && level(event) === 'high'} />
                </li>
              ))}
            </ol>
          )}
          {visible.length > shown && (
            <button
              type="button"
              className="button button--secondary domino-feed__more"
              onClick={() => setShown((n) => n + OVERVIEW_PAGE)}
            >
              {visible.length - shown > OVERVIEW_PAGE
                ? `Показать ещё ${OVERVIEW_PAGE} из ${visible.length - shown}`
                : `Показать ещё ${visible.length - shown}`}
            </button>
          )}
          <p className="list-meta">
            По {OVERVIEW_NEWS_PER_COMPANY} самых значимых новостей из ленты каждой компании. Полная лента — на странице
            компании.
          </p>
        </section>

        <aside className="domino-home__side">
          <CompaniesCard companies={companies} total={total} feeds={feeds} />
          <HowItWorks />
        </aside>
      </div>
    </>
  );
}

function FilterChip({ active, onClick, children }: { active: boolean; onClick: () => void; children: string }) {
  return (
    <button
      type="button"
      className={active ? 'filter-chip is-active' : 'filter-chip'}
      aria-pressed={active}
      onClick={onClick}
    >
      {children}
    </button>
  );
}

function EventCard({
  event,
  lead,
  featured,
}: {
  event: OverviewEvent;
  lead: OverviewEvent['entries'][number];
  featured: boolean;
}) {
  const { news } = event;
  const description = news.summary?.trim() || (news.body_text.trim() ? excerpt(news.body_text, 180) : null);
  const url = newsUrl(lead.company.company_id, news.news_id);
  return (
    <article className={featured ? 'event-card event-card--featured' : 'event-card'}>
      <div className="event-card__body">
        {featured && (
          <p className="event-card__eyebrow">
            Главное событие <span>· самое значимое в ленте</span>
          </p>
        )}
        <p className="event-card__meta">
          <RelevanceBadge level={lead.ranked.relevance_level} />
          <span>
            {news.source_name ?? 'Источник не указан'} · {formatDateTime(news.published_at)}
          </span>
        </p>
        <h3 className="event-card__title">
          <Link to={url} state={{ ranked: lead.ranked }}>
            {news.title}
          </Link>
        </h3>
        {description && <p className="event-card__text">{description}</p>}
        <div className="event-card__footer">
          <ul className="event-card__companies" aria-label="Для каких компаний">
            {event.entries.map(({ company, ranked }) => (
              <li key={company.company_id}>
                <Link
                  to={newsUrl(company.company_id, news.news_id)}
                  state={{ ranked }}
                  className={`company-chip company-chip--${ranked.relevance_level}`}
                  title={`${company.display_name}: ${ranked.relevance_level === 'high' ? 'высокая' : ranked.relevance_level === 'medium' ? 'средняя' : 'низкая'} значимость`}
                >
                  {shortCompanyName(company.display_name)}
                </Link>
              </li>
            ))}
          </ul>
          <details className="event-card__why">
            <summary>Почему в ленте</summary>
            <ReasonsLine item={lead.ranked} />
            {lead.ranked.relevance_reasons.length === 0 && (
              <p className="muted">Совпадений с профилем компании не найдено.</p>
            )}
          </details>
          <Link
            to={url}
            state={{ ranked: lead.ranked }}
            className={featured ? 'button button--primary' : 'text-action'}
          >
            Разобрать событие
            <Icon name="chevronRight" size={16} />
          </Link>
        </div>
      </div>
      <TopicArt topics={news.topics} />
    </article>
  );
}

function CompaniesCard({ companies, total, feeds }: Pick<OverviewProps, 'companies' | 'total' | 'feeds'>) {
  const feedOf = new Map(feeds.map((f) => [f.company.company_id, f]));
  return (
    <section className="side-card" aria-labelledby="side-companies-title">
      <h2 className="side-card__title" id="side-companies-title">
        Ваши компании
      </h2>
      <ul className="company-rows">
        {companies.map((company) => {
          const feed = feedOf.get(company.company_id);
          const high = feed?.items.filter((i) => i.relevance_level === 'high').length ?? 0;
          const url = `/companies/${encodeURIComponent(company.company_id)}`;
          // The profile line stays available on hover; the list itself shows only name and signal.
          const details = [
            company.okved_name ?? 'деятельность не указана',
            company.region ?? 'регион не указан',
            company.client_type ? clientTypeLabel(company.client_type) : 'статус клиента неизвестен',
            company.is_large_business === true && company.revenue_amount !== null && 'выручка компании >15 млрд ₽',
          ]
            .filter(Boolean)
            .join(' · ');
          return (
            <li key={company.company_id} className="company-row">
              <CompanyAvatar name={company.display_name} id={company.company_id} />
              <div className="company-row__body">
                <Link to={url} className="company-row__name" title={details}>
                  {company.display_name}
                </Link>
                {feed && (
                  <span className={high > 0 ? 'company-row__signal is-high' : 'company-row__signal'}>
                    {feed.failed
                      ? 'лента не загрузилась'
                      : high > 0
                        ? `${eventsLabel(high)} высокой значимости`
                        : 'событий высокой значимости нет'}
                  </span>
                )}
              </div>
              <div className="company-row__links">
                <Link to={url} aria-label={`Лента компании ${company.display_name}`}>
                  Лента
                </Link>
                <Link to={`${url}/graph`} aria-label={`Финансовые связи компании ${company.display_name}`}>
                  Связи
                </Link>
              </div>
            </li>
          );
        })}
      </ul>
      {total > companies.length && (
        <p className="muted side-card__more">
          Показаны первые {companies.length} из {total}.
        </p>
      )}
    </section>
  );
}

/** Only what the product really does: the feed, the company match and the sourced AI analysis. */
const STEPS: { icon: 'statement' | 'counterparties' | 'graph'; title: string; text: string }[] = [
  { icon: 'statement', title: 'Новость', text: 'Публикация с источником' },
  { icon: 'counterparties', title: 'Подбор компании', text: 'Отрасль, продукты, роль' },
  { icon: 'graph', title: 'Разбор с источниками', text: 'Факты и гипотезы AI' },
];

function HowItWorks() {
  return (
    <section className="how-it-works" aria-labelledby="how-title">
      <div className="how-it-works__head">
        <h2 className="side-card__title" id="how-title">
          Как работает Домино
        </h2>
        <p className="how-it-works__lead">
          Связываем новости рынка с вашими компаниями и показываем, на что обратить внимание.
        </p>
      </div>
      <ol className="how-it-works__steps">
        {STEPS.map((step) => (
          <li key={step.title}>
            <span className="how-it-works__icon" aria-hidden="true">
              <Icon name={step.icon} size={20} />
            </span>
            <strong>{step.title}</strong>
            <span className="how-it-works__text">{step.text}</span>
          </li>
        ))}
      </ol>
      <p className="how-it-works__note">Выводы помогают оценить событие и не являются инвестиционной рекомендацией.</p>
    </section>
  );
}
