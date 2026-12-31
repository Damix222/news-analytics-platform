import { Link } from 'react-router-dom';
import { api } from '../api';
import type { CompanyProfile, RankedNews } from '../api/types';
import { DOMINO_PATH } from '../components/Layout';
import { Icon, type IconName } from '../components/Icon';
import { RelevanceBadge } from '../components/NewsParts';
import { CompanyAvatar } from '../components/CompanyAvatar';
import { ErrorState } from '../components/States';
import { useApi } from '../hooks/useApi';

/** Companies previewed in the widget; the full list lives in the Domino section. */
export const WIDGET_COMPANIES = 3;

const QUICK_ACTIONS: [IconName, string][] = [
  ['download', 'Скачать выписку'],
  ['import', 'Импорт платежей'],
  ['plus', 'Создать платёж'],
];

const TASKS = ['Подписать и отправить', 'В работе у банка', 'Отклонённые', 'Черновики', 'Оплатить'];

/**
 * Stand-in for the Alfa-Business main screen. Only the Domino entry points are live:
 * the bank blocks are context, carry no figures and are marked as unavailable.
 */
export function HomePage() {
  return (
    <section className="page home">
      <h1 className="visually-hidden">Главная Альфа-Бизнеса (демо)</h1>
      <div className="quick-actions" aria-label="Действия банка, недоступные в демо">
        {QUICK_ACTIONS.map(([icon, label]) => (
          <span key={label} className="quick-action" title="Недоступно в демо-версии">
            <Icon name={icon} />
            {label}
          </span>
        ))}
        <span className="quick-action quick-action--more" title="Недоступно в демо-версии">
          Ещё
        </span>
      </div>

      <div className="hero">
        <div className="hero__balance">
          <p className="hero__label">Остаток на счетах</p>
          <p className="hero__amount">
            <span aria-hidden="true">••• ••• ₽</span>
            <span className="visually-hidden">скрыт</span>
            <Icon name="eyeOff" size={22} className="hero__amount-icon" />
          </p>
          <p className="hero__note">Счета в демо не подключены, суммы не показываются.</p>
          <div className="hero__tiles">
            <span className="hero__tile">
              <span className="hero__tile-icon">
                <Icon name="accounts" />
              </span>
              <span>
                Счета
                <span className="hero__tile-caption">выписки и реквизиты</span>
              </span>
            </span>
            <span className="hero__tile">
              <span className="hero__tile-icon">
                <Icon name="card" />
              </span>
              <span>
                Бизнес-карты
                <span className="hero__tile-caption">реквизиты и операции</span>
              </span>
            </span>
          </div>
        </div>

        <div className="hero__tasks">
          <p className="hero__heading">Дела в работе</p>
          <ul>
            {TASKS.map((task) => (
              <li key={task}>
                {task}
                <span className="hero__dash" aria-hidden="true">
                  —
                </span>
              </li>
            ))}
          </ul>
        </div>

        <Link to={DOMINO_PATH} className="hero__promo">
          <span className="pill pill--new">новое</span>
          <span className="hero__promo-title">Эффект Домино</span>
          <span className="hero__promo-text">Какие новости рынка касаются ваших компаний и чем они могут обернуться</span>
          <span className="hero__promo-cta">
            Открыть <Icon name="chevronRight" size={18} />
          </span>
          <DominoArt />
        </Link>
      </div>

      <div className="home__tabs" aria-hidden="true">
        <span className="home__tab is-active">Сводка</span>
        <span className="home__tab">Счета на главной</span>
        <span className="home__tab">Мультибанк</span>
      </div>

      <div className="home__grid">
        <DominoWidget />
        <aside className="widget widget--about">
          <h2 className="widget__title">Это демо-экран</h2>
          <p>
            Главная страница повторяет устройство Альфа-Бизнеса, чтобы показать, где живёт новый раздел. Работает
            только «Эффект Домино»: остальные блоки банка здесь для контекста.
          </p>
          <p className="muted">Все компании и новости вымышлены. Реальных счетов и платежей нет.</p>
        </aside>
      </div>
    </section>
  );
}

interface WidgetRow {
  company: CompanyProfile;
  top: RankedNews | null;
  failed: boolean;
}

function DominoWidget() {
  const { state, retry } = useApi(async (signal) => {
    await api.getMe(signal);
    const companies = await api.listCompanies({ limit: 20, offset: 0, large_only: true }, signal);
    const shown = companies.items.slice(0, WIDGET_COMPANIES);
    // One feed failing must not hide the other companies.
    const feeds = await Promise.allSettled(
      shown.map((c) => api.listNews({ company_id: c.company_id, limit: 1, offset: 0 }, signal)),
    );
    const rows: WidgetRow[] = shown.map((company, i) => {
      const feed = feeds[i]!;
      return feed.status === 'fulfilled'
        ? { company, top: feed.value.items[0] ?? null, failed: false }
        : { company, top: null, failed: true };
    });
    return { rows, total: companies.total };
  }, []);

  return (
    <section className="widget widget--domino" aria-labelledby="domino-widget-title">
      <header className="widget__header">
        <span className="widget__icon">
          <Icon name="domino" size={22} />
        </span>
        <div>
          <h2 className="widget__title" id="domino-widget-title">
            Эффект Домино
          </h2>
          <p className="widget__subtitle">Главная новость для каждой компании, по значимости для вашей роли</p>
        </div>
        <Link to={DOMINO_PATH} className="widget__more" aria-label="Открыть раздел «Эффект Домино»">
          <Icon name="chevronRight" />
        </Link>
      </header>

      {state.status === 'loading' && (
        <ul className="widget__rows" aria-busy="true" aria-label="Загружаем компании">
          {Array.from({ length: WIDGET_COMPANIES }, (_, i) => (
            <li key={i} className="widget-row widget-row--skeleton" aria-hidden="true">
              <span className="skeleton skeleton--avatar" />
              <span className="skeleton skeleton--line" />
            </li>
          ))}
        </ul>
      )}
      {state.status === 'error' && <ErrorState error={state.error} onRetry={retry} />}
      {state.status === 'success' &&
        (state.data.rows.length === 0 ? (
          <div className="widget__empty">
            <p>Нет компаний с выручкой больше 15 млрд ₽, доступных этой роли.</p>
            <Link to={DOMINO_PATH} className="button button--secondary">
              Все доступные компании
            </Link>
          </div>
        ) : (
          <>
            <ul className="widget__rows">
              {state.data.rows.map((row) => (
                <WidgetCompanyRow key={row.company.company_id} row={row} />
              ))}
            </ul>
            <Link to={DOMINO_PATH} className="widget__footer-link">
              {state.data.total > state.data.rows.length
                ? `Все компании: ${state.data.total}`
                : 'Открыть раздел'}
              <Icon name="chevronRight" size={16} />
            </Link>
          </>
        ))}
    </section>
  );
}

function WidgetCompanyRow({ row }: { row: WidgetRow }) {
  const { company, top } = row;
  const feedUrl = `/companies/${encodeURIComponent(company.company_id)}`;
  return (
    <li className="widget-row">
      <CompanyAvatar name={company.display_name} id={company.company_id} />
      <div className="widget-row__body">
        <Link to={feedUrl} className="widget-row__company">
          {company.display_name}
        </Link>
        {top ? (
          <p className="widget-row__news">
            <RelevanceBadge level={top.relevance_level} />
            <Link
              to={`${feedUrl}/news/${encodeURIComponent(top.news.news_id)}`}
              state={{ ranked: top }}
              className="widget-row__news-link"
            >
              {top.news.title}
            </Link>
          </p>
        ) : (
          <p className="widget-row__news muted">
            {row.failed ? 'Ленту не удалось загрузить, откройте компанию.' : 'Новостей для компании пока нет.'}
          </p>
        )}
      </div>
    </li>
  );
}

/** Three falling tiles: the section's illustration, drawn for the prototype. */
function DominoArt() {
  return (
    <svg className="hero__art" viewBox="0 0 220 160" aria-hidden="true" focusable="false">
      <g transform="translate(26 40) rotate(-4)">
        <rect width="44" height="88" rx="10" fill="#fff" />
        <path d="M8 44h28" stroke="#d9dde3" strokeWidth="2" />
        <circle cx="22" cy="22" r="4" fill="#ef3124" />
        <circle cx="15" cy="60" r="3.5" fill="#1f2a37" />
        <circle cx="29" cy="72" r="3.5" fill="#1f2a37" />
      </g>
      <g transform="translate(92 34) rotate(14)">
        <rect width="44" height="88" rx="10" fill="#fff" fillOpacity=".86" />
        <path d="M8 44h28" stroke="#d9dde3" strokeWidth="2" />
        <circle cx="15" cy="16" r="3.5" fill="#1f2a37" />
        <circle cx="29" cy="28" r="3.5" fill="#1f2a37" />
        <circle cx="22" cy="66" r="4" fill="#ef3124" />
      </g>
      <g transform="translate(160 44) rotate(34)">
        <rect width="44" height="88" rx="10" fill="#fff" fillOpacity=".62" />
        <path d="M8 44h28" stroke="#d9dde3" strokeWidth="2" />
        <circle cx="22" cy="22" r="4" fill="#ef3124" />
      </g>
    </svg>
  );
}

