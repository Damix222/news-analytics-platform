import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type KeyboardEvent,
  type ReactNode,
} from 'react';
import { ApiError, api } from '../api';
import {
  CSV_FIELD_LABELS,
  EXTRACTION_METHOD_LABELS,
  REVIEW_STATUS_LABELS,
  clientTypeLabel,
  parseSourceRef,
} from '../api/dictionaries';
import type { BankEvidence, CompanyProfile, NewsItem, ProductFlag, SourceRef } from '../api/types';
import { HISTORICAL_AFTER_MONTHS, formatDateTime, formatRub, isHistorical, safeHttpUrl } from '../format';
import { useApi } from '../hooks/useApi';
import { LoadingState, describeError } from './States';

/**
 * Side panel that explains one source_ref. It only shows data the UI already
 * has or the backend returns for that ref; it never fills gaps itself.
 */
interface SourceDrawerContextValue {
  open: (ref: SourceRef) => void;
  company: CompanyProfile | null;
  news: NewsItem[];
}

const SourceDrawerContext = createContext<SourceDrawerContextValue | null>(null);

export interface SourceDrawerProviderProps {
  /** Profile already loaded on the screen, for `company:` refs. */
  company: CompanyProfile | null;
  /** Articles already loaded on the screen; other `news:` refs are fetched. */
  news: NewsItem[];
  children: ReactNode;
}

export function SourceDrawerProvider({ company, news, children }: SourceDrawerProviderProps) {
  const [current, setCurrent] = useState<SourceRef | null>(null);
  // Focus goes back to the chip that opened the panel.
  const openerRef = useRef<HTMLElement | null>(null);

  const open = useCallback((ref: SourceRef) => {
    openerRef.current = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    setCurrent(ref);
  }, []);
  const close = useCallback(() => {
    setCurrent(null);
    openerRef.current?.focus();
  }, []);

  const value = useMemo(() => ({ open, company, news }), [open, company, news]);
  return (
    <SourceDrawerContext.Provider value={value}>
      {children}
      {current && <SourceDrawer sourceRef={current} company={company} news={news} onClose={close} />}
    </SourceDrawerContext.Provider>
  );
}

const SOURCE_KIND_TITLES = {
  news: 'Новость',
  company: 'Профиль компании',
  payment: 'Платёжная связь',
  bank: 'Материал Альфа-Банка',
  unknown: 'Источник',
} as const;

/** Readable chip for a source_ref; opens the panel when a provider is present. */
export function SourceRefChip({ sourceRef }: { sourceRef: SourceRef }) {
  const drawer = useContext(SourceDrawerContext);
  const parsed = parseSourceRef(sourceRef);
  let label: string;
  switch (parsed.kind) {
    case 'news':
      label = drawer?.news.some((n) => n.news_id === parsed.newsId) ? 'Новость' : 'Другая новость';
      break;
    case 'company':
      label = `Профиль компании${parsed.field ? `: ${CSV_FIELD_LABELS[parsed.field] ?? 'поле профиля'}` : ''}`;
      break;
    case 'payment':
      label = 'Платёжная связь';
      break;
    case 'bank':
      label = 'Материал банка';
      break;
    default:
      return <span className="chip chip--muted">Источник не распознан</span>;
  }
  if (!drawer) return <span className="chip chip--source">{label}</span>;
  return (
    <button
      type="button"
      className="chip chip--source chip--button"
      aria-haspopup="dialog"
      onClick={() => drawer.open(sourceRef)}
    >
      {label}
    </button>
  );
}

/** `compact` folds a long list behind «Источники: N», so the conclusion stays readable. */
export function SourceRefs({ refs, compact = false }: { refs: SourceRef[]; compact?: boolean }) {
  if (refs.length === 0) return null;
  if (compact && refs.length > 2) {
    return (
      <details className="source-refs source-refs--folded">
        <summary>Источники: {refs.length}</summary>
        <div className="source-refs__list">
          {refs.map((ref) => (
            <SourceRefChip key={ref} sourceRef={ref} />
          ))}
        </div>
      </details>
    );
  }
  return (
    <div className="source-refs">
      <span className="muted">Источники:</span>
      {refs.map((ref) => (
        <SourceRefChip key={ref} sourceRef={ref} />
      ))}
    </div>
  );
}

const FOCUSABLE = 'a[href], button:not([disabled]), input, select, textarea, [tabindex]:not([tabindex="-1"])';

function SourceDrawer({
  sourceRef,
  company,
  news,
  onClose,
}: {
  sourceRef: SourceRef;
  company: CompanyProfile | null;
  news: NewsItem[];
  onClose: () => void;
}) {
  const panelRef = useRef<HTMLDivElement>(null);
  const closeRef = useRef<HTMLButtonElement>(null);
  const parsed = parseSourceRef(sourceRef);

  useEffect(() => {
    closeRef.current?.focus();
  }, [sourceRef]);

  function onKeyDown(event: KeyboardEvent) {
    if (event.key === 'Escape') {
      event.stopPropagation();
      onClose();
      return;
    }
    if (event.key !== 'Tab' || !panelRef.current) return;
    // Keep keyboard focus inside the panel while it is open.
    const items = Array.from(panelRef.current.querySelectorAll<HTMLElement>(FOCUSABLE));
    const first = items[0];
    const last = items[items.length - 1];
    if (!first || !last) return;
    if (event.shiftKey && document.activeElement === first) {
      event.preventDefault();
      last.focus();
    } else if (!event.shiftKey && document.activeElement === last) {
      event.preventDefault();
      first.focus();
    }
  }

  return (
    <div className="drawer" onKeyDown={onKeyDown}>
      <div className="drawer__backdrop" aria-hidden="true" onClick={onClose} />
      <div
        ref={panelRef}
        className="drawer__panel"
        role="dialog"
        aria-modal="true"
        aria-labelledby="source-drawer-title"
      >
        <header className="drawer__header">
          <h2 id="source-drawer-title" className="drawer__title">
            {SOURCE_KIND_TITLES[parsed.kind]}
          </h2>
          <button ref={closeRef} type="button" className="drawer__close" aria-label="Закрыть" onClick={onClose}>
            ×
          </button>
        </header>
        <div className="drawer__body">
          {parsed.kind === 'news' && <NewsSource newsId={parsed.newsId} known={news} />}
          {parsed.kind === 'company' && (
            <CompanySource companyId={parsed.companyId} field={parsed.field} company={company} />
          )}
          {parsed.kind === 'payment' && <PaymentSource />}
          {parsed.kind === 'bank' && <BankSource evidenceId={parsed.evidenceId} />}
          {parsed.kind === 'unknown' && <p className="muted">Ссылка на источник не распознана.</p>}
        </div>
      </div>
    </div>
  );
}

function SourceError({ error, what }: { error: unknown; what: string }) {
  const { title, hint } =
    error instanceof ApiError && error.status === 404
      ? {
          title: `${what} не найден`,
          hint: 'Сервер не вернул данные: источник отсутствует или раздел backend ещё не подключён.',
        }
      : describeError(error);
  return (
    <div className="state state--error" role="alert">
      <p className="state__title">{title}</p>
      <p className="state__hint">{hint}</p>
    </div>
  );
}

function SourceMismatch() {
  return (
    <div className="state state--error" role="alert">
      <p className="state__title">Сервер вернул другой источник</p>
      <p className="state__hint">Идентификатор ответа не совпадает с запрошенным, поэтому содержимое не показывается.</p>
    </div>
  );
}

function NewsSource({ newsId, known }: { newsId: string; known: NewsItem[] }) {
  const loaded = known.find((n) => n.news_id === newsId) ?? null;
  if (loaded) return <NewsSourceView news={loaded} />;
  return <FetchedNews newsId={newsId} />;
}

function FetchedNews({ newsId }: { newsId: string }) {
  const { state } = useApi((signal) => api.getNews(newsId, signal), [newsId]);
  if (state.status === 'loading') return <LoadingState label="Загружаем новость…" />;
  if (state.status === 'error') return <SourceError error={state.error} what="Источник" />;
  // Never show an article the server returned for a different id.
  if (state.data.news_id !== newsId) return <SourceMismatch />;
  return <NewsSourceView news={state.data} />;
}

function NewsSourceView({ news }: { news: NewsItem }) {
  const href = safeHttpUrl(news.source_url);
  return (
    <>
      <p className="drawer__lead">{news.title}</p>
      <dl className="drawer__facts">
        <dt>Источник</dt>
        <dd>{news.source_name ?? 'не указан'}</dd>
        <dt>Опубликовано</dt>
        <dd>{formatDateTime(news.published_at)}</dd>
      </dl>
      {href ? (
        <a className="source-link" href={href} target="_blank" rel="noopener noreferrer">
          Открыть первоисточник ↗
        </a>
      ) : (
        <p className="muted">Ссылка на первоисточник некорректна</p>
      )}
    </>
  );
}

const PRODUCT_FIELDS: Record<string, ProductFlag> = {
  CL_PRODUCT_RKO_MARK: 'rko',
  CL_PRODUCT_GAR_MARK: 'gar',
  CL_PRODUCT_LOA_MARK: 'loa',
  CL_PRODUCT_LEA_MARK: 'lea',
  CL_PRODUCT_DEP_MARK: 'dep',
  CL_PRODUCT_ZPP_MARK: 'zpp',
  FACTORING_MARK: 'factoring',
};

const yesNo = (value: boolean | null) => (value === null ? null : value ? 'да' : 'нет');

/**
 * Value of a CSV field as the public CompanyProfile exposes it.
 * `undefined` = the field is not part of the DTO; `null` = the DTO has no value.
 */
export function companyFieldValue(company: CompanyProfile, field: string): string | null | undefined {
  const product = PRODUCT_FIELDS[field];
  if (product) return yesNo(company.product_flags[product]);
  switch (field) {
    case 'SYNTHETIC_U':
      return company.company_id;
    case 'MAINOKVED_CODE':
      return company.okved_code;
    case 'MAINOKVED_NAME':
      return company.okved_name;
    case 'AMOUNT_WORKERS_FNS_GRADATION':
      return company.employee_fns_band;
    case 'AMOUNT_WORKERS_SPARK_GRADATION':
      return company.employee_spark_band;
    case 'CL_TYPE':
      return company.client_type === null ? null : clientTypeLabel(company.client_type);
    case 'FTS_FLAG':
      return yesNo(company.fts_flag);
    case 'FTS_COUNTRY_NAME':
      return company.fts_country_name;
    case 'REVENUE_COMPANY':
      return company.revenue_amount === null ? null : formatRub(company.revenue_amount);
    case 'GROUP_ID':
      return company.group_id;
    case 'CITY':
      return company.city;
    case 'REGION':
      return company.region;
    default:
      return undefined;
  }
}

function CompanySource({
  companyId,
  field,
  company,
}: {
  companyId: string;
  field: string | null;
  company: CompanyProfile | null;
}) {
  const fieldLabel = field ? (CSV_FIELD_LABELS[field] ?? 'Поле профиля') : null;
  const profile = company?.company_id === companyId ? company : null;
  const value = profile && field ? companyFieldValue(profile, field) : undefined;
  return (
    <>
      <p className="drawer__lead">{profile ? profile.display_name : 'Профиль компании из данных банка'}</p>
      {fieldLabel ? (
        <dl className="drawer__facts">
          <dt>{fieldLabel}</dt>
          <dd>
            {!profile
              ? 'профиль этой компании не загружен на экране'
              : value === undefined
                ? 'Поле не передаётся в публичном DTO; значение неизвестно'
                : (value ?? 'в профиле не указано')}
          </dd>
        </dl>
      ) : (
        <p className="muted">Ссылка указывает на профиль компании в целом, без конкретного поля.</p>
      )}
      <p className="muted">Источник: выгрузка профилей компаний банка.</p>
    </>
  );
}

function PaymentSource() {
  return (
    <>
      <p className="drawer__lead">Наблюдаемая платёжная связь из выгрузки платежей.</p>
      <p className="muted">
        Детали этой связи (стороны, суммы, число платежей) появятся вместе с графом связей компании. Сейчас они на
        экране не показываются.
      </p>
    </>
  );
}

function BankSource({ evidenceId }: { evidenceId: string }) {
  const { state } = useApi((signal) => api.getBankEvidence(evidenceId, signal), [evidenceId]);
  if (state.status === 'loading') return <LoadingState label="Загружаем материал банка…" />;
  if (state.status === 'error') return <SourceError error={state.error} what="Фрагмент материала" />;
  if (state.data.evidence_id !== evidenceId) return <SourceMismatch />;
  return <BankEvidenceDetails evidence={state.data} />;
}

const documentDateFormat = new Intl.DateTimeFormat('ru-RU', {
  day: 'numeric',
  month: 'long',
  year: 'numeric',
  timeZone: 'UTC',
});

export function BankEvidenceDetails({ evidence, now = new Date() }: { evidence: BankEvidence; now?: Date }) {
  // Same rule as the bank position card, counted from today since the panel has no analysis date.
  const historical = evidence.document_date !== null && isHistorical(evidence.document_date, now.toISOString());
  const year = evidence.document_date?.slice(0, 4);
  return (
    <>
      <p className="drawer__lead">{evidence.document_title}</p>
      {evidence.review_status !== 'reviewed' && (
        <p className="notice notice--strong" role="note">
          {REVIEW_STATUS_LABELS[evidence.review_status]}.
        </p>
      )}
      {historical && (
        <p className="notice" role="note">
          Исторический материал {year} года (старше {HISTORICAL_AFTER_MONTHS} месяцев), не текущая позиция банка.
        </p>
      )}
      <dl className="drawer__facts">
        <dt>Дата документа</dt>
        <dd>
          {evidence.document_date
            ? documentDateFormat.format(new Date(`${evidence.document_date}T00:00:00Z`))
            : 'дата неизвестна'}
        </dd>
        <dt>Страница</dt>
        <dd>{evidence.page_number}</dd>
        <dt>Статус проверки</dt>
        <dd>{REVIEW_STATUS_LABELS[evidence.review_status]}</dd>
      </dl>
      {/* Only a reviewed fragment may be quoted; unverified OCR text is never shown as a quote. */}
      {evidence.review_status === 'reviewed' && (
        <figure className="drawer__quote">
          <blockquote>{evidence.text}</blockquote>
          <figcaption className="muted">
            Текст фрагмента: {EXTRACTION_METHOD_LABELS[evidence.extraction_method]}
          </figcaption>
        </figure>
      )}
    </>
  );
}
