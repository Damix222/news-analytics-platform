import { useEffect, useRef, useState } from 'react';
import { ApiError, api } from '../api';
import { ANALYSIS_FAILURE_REASONS, ANALYSIS_STATE_LABELS, CLAIM_KIND_LABELS } from '../api/dictionaries';
import type {
  AnalysisExecutionMode,
  AnalysisState,
  AnalysisStatus,
  BankEvidence,
  BankPosition,
  BusinessInsight,
  Claim,
  EvidenceLinkedItem,
  LlmMode,
  TaskError,
} from '../api/types';
import { forgetAnalysisId, recallAnalysisId, rememberAnalysisId } from '../analysisMemory';
import type { ApiMode } from '../config';
import { HISTORICAL_AFTER_MONTHS, formatDateTime, isHistorical } from '../format';
import { useApi } from '../hooks/useApi';
import { AnalysisQuestions } from './AnalysisQuestions';
import { AnalysisTrace } from './AnalysisTrace';
import { Icon, type IconName } from './Icon';
import { SourceRefs } from './SourceDrawer';
import { ErrorState, LoadingState, describeError } from './States';

export const ANALYSIS_POLL_INTERVAL_MS = 2000;
/** Required by the organizers on every analytical result. */
export const INVESTMENT_DISCLAIMER = 'Не является инвестиционной рекомендацией.';
/** A mock analysis takes milliseconds, so the first check comes sooner than the regular interval. */
export const ANALYSIS_FIRST_POLL_MS = 500;

/**
 * Server-side steps before a result. BE-06A goes queued → running → verifying and never reports
 * `planning`, so that step is shown only when the server actually sends it.
 */
const PROGRESS_STEPS: AnalysisState[] = ['queued', 'running', 'verifying'];
const progressSteps = (state: AnalysisState | null): AnalysisState[] =>
  state === 'planning' ? ['queued', 'planning', 'running', 'verifying'] : PROGRESS_STEPS;

type Run =
  | { phase: 'idle' }
  | { phase: 'running'; status: AnalysisStatus | null }
  | { phase: 'completed'; status: AnalysisStatus; insight: BusinessInsight }
  /** `analysisId` is null when the analysis finished but its result was rejected by the client. */
  | { phase: 'failed'; error: TaskError | null; message: string; analysisId: string | null }
  /**
   * `analysisId` is set when the server already accepted the analysis: retry resumes polling it.
   * `creating` marks a refused POST /analyses, so 404 means a missing article or company.
   */
  | { phase: 'error'; error: unknown; analysisId: string | null; creating: boolean };

function wait(ms: number, signal: AbortSignal) {
  return new Promise<void>((resolve, reject) => {
    const timer = setTimeout(resolve, ms);
    signal.addEventListener(
      'abort',
      () => {
        clearTimeout(timer);
        reject(new DOMException('Aborted', 'AbortError'));
      },
      { once: true },
    );
  });
}

const isCode = (error: unknown, code: string) => error instanceof ApiError && error.code === code;

/** A failed analysis: the known reason in Russian, otherwise the backend message. */
function failureMessage(error: TaskError | null): string {
  if (!error) return 'Сервер не сообщил причину ошибки.';
  return ANALYSIS_FAILURE_REASONS[error.code] ?? error.message;
}

/** POST /analyses is routed in BE-06A: 404 is the article or company, not a missing route. */
const CREATE_NOT_FOUND = {
  title: 'Новость или компания не найдена',
  hint: 'Сервер не нашёл эту новость или профиль компании, анализ не создан. Обновите страницу или выберите другую новость.',
};
/** 404 while polling: the analysis is gone or belongs to another demo role. */
const POLL_NOT_FOUND = {
  title: 'Анализ не найден',
  hint: 'Сервер больше не отдаёт этот анализ: он мог быть запущен под другой ролью. Запустите анализ заново.',
};

export interface AnalysisPanelProps {
  companyId: string;
  newsId: string;
  mode: ApiMode;
  pollIntervalMs?: number;
}

/** P0 step 5: start an analysis, poll its status and show the BusinessInsight. */
export function AnalysisPanel({
  companyId,
  newsId,
  mode,
  pollIntervalMs = ANALYSIS_POLL_INTERVAL_MS,
}: AnalysisPanelProps) {
  const [run, setRun] = useState<Run>({ phase: 'idle' });
  const controllerRef = useRef<AbortController | null>(null);
  // One /capabilities request serves the start button and «Уточнить у AI».
  // Loading or an error: the mode is unknown and is never guessed.
  const { state: capabilities } = useApi((signal) => api.getCapabilities(signal), []);
  const execution = capabilities.status === 'success' ? capabilities.data.analysis_execution_mode : null;

  // Reopening the article in this tab shows the analysis accepted earlier instead of a new run.
  // Leaving the page stops polling.
  useEffect(() => {
    const knownId = recallAnalysisId(companyId, newsId);
    if (knownId) void execute(knownId, { quietIfGone: true });
    else setRun({ phase: 'idle' });
    return () => controllerRef.current?.abort();
  }, [companyId, newsId]);

  /**
   * Without `existingId` creates a new analysis; with it only resumes polling, so no duplicate LLM run.
   * `quietIfGone`: a remembered id the server no longer knows just returns to the start button.
   */
  async function execute(existingId: string | null, { quietIfGone = false } = {}) {
    controllerRef.current?.abort();
    const controller = new AbortController();
    controllerRef.current = controller;
    const { signal } = controller;
    setRun({ phase: 'running', status: null });

    let analysisId = existingId;
    try {
      let status = existingId
        ? await api.getAnalysis(existingId, signal)
        : await api.createAnalysis({ company_id: companyId, news_id: newsId, scope: 'company' }, signal);
      analysisId = status.analysis_id;
      rememberAnalysisId(companyId, newsId, analysisId);
      let interval = Math.min(ANALYSIS_FIRST_POLL_MS, pollIntervalMs);
      while (status.status !== 'completed' && status.status !== 'failed') {
        setRun({ phase: 'running', status });
        await wait(interval, signal);
        interval = pollIntervalMs;
        status = await api.getAnalysis(status.analysis_id, signal);
      }
      if (signal.aborted) return;

      if (status.status === 'failed') {
        setRun({
          phase: 'failed',
          error: status.error,
          message: failureMessage(status.error),
          analysisId: status.analysis_id,
        });
      } else if (!status.insight || status.insight.company_id !== companyId || status.insight.news_id !== newsId) {
        // Never show a result that does not belong to this company and article.
        setRun({
          phase: 'failed',
          error: null,
          message: 'Сервер завершил анализ без результата для этой новости и компании.',
          analysisId: null,
        });
      } else {
        setRun({ phase: 'completed', status, insight: status.insight });
      }
    } catch (error) {
      if (signal.aborted) return;
      if (analysisId === null && isCode(error, 'analysis_already_active')) {
        // The 409 body has no analysis_id. Follow the one this tab remembers only while it is still
        // active: a finished one is an earlier run, not the analysis the server is busy with.
        const knownId = recallAnalysisId(companyId, newsId);
        const known = knownId ? await api.getAnalysis(knownId, signal).catch(() => null) : null;
        if (signal.aborted) return;
        if (known && known.status !== 'completed' && known.status !== 'failed') return void execute(known.analysis_id);
      }
      // A 404 while polling means the accepted analysis is gone: retry has to start a new one.
      const gone = error instanceof ApiError && error.status === 404;
      if (gone && analysisId) {
        forgetAnalysisId(companyId, newsId, analysisId);
        if (quietIfGone) return setRun({ phase: 'idle' });
      }
      setRun({ phase: 'error', error, analysisId: gone ? null : analysisId, creating: analysisId === null });
    }
  }

  const start = () => execute(null);

  return (
    <section className="panel analysis" aria-labelledby="analysis-title">
      <h2 className="panel__title" id="analysis-title">
        Что это значит для компании
      </h2>

      {run.phase === 'idle' && <AnalysisIntro mode={mode} execution={execution} onStart={start} />}

      {run.phase === 'running' && <AnalysisProgress state={run.status?.status ?? null} />}

      {run.phase === 'failed' && (
        <>
          <div className="state state--error" role="alert">
            <p className="state__title">Анализ завершился ошибкой</p>
            <p className="state__hint">{run.message}</p>
            <p className="state__hint">Результат не сформирован, выводов AI на этом экране нет.</p>
            <button type="button" className="button button--secondary" onClick={start}>
              Запустить новый анализ
            </button>
          </div>
          {run.analysisId && <AnalysisTrace analysisId={run.analysisId} />}
        </>
      )}

      {run.phase === 'error' && <AnalysisError run={run} onRetry={() => execute(run.analysisId)} />}

      {run.phase === 'completed' && (
        <>
          <InsightView insight={run.insight} llmMode={worstMode(run.status.llm_mode, run.insight.llm_mode)} />
          <AnalysisQuestions
            analysisId={run.status.analysis_id}
            insight={run.insight}
            mode={mode}
            execution={execution}
          />
          <AnalysisTrace analysisId={run.status.analysis_id} />
        </>
      )}
    </section>
  );
}

function AnalysisError({
  run,
  onRetry,
}: {
  run: Extract<Run, { phase: 'error' }>;
  onRetry: () => void;
}) {
  const { error, analysisId, creating } = run;
  const notFound = error instanceof ApiError && error.status === 404;
  // Retrying cannot help until the backend is restarted in mock mode.
  if (isCode(error, 'analysis_execution_disabled')) return <ErrorState error={error} />;
  if (!notFound && !isCode(error, 'analysis_already_active')) {
    return (
      <>
        <ErrorState error={error} onRetry={onRetry} />
        {analysisId && (
          <p className="muted">Повтор продолжит проверку уже запущенного анализа, новый анализ не создаётся.</p>
        )}
      </>
    );
  }

  // The 409 body is a plain ErrorResponse without the active analysis_id, so it cannot be followed here.
  const { title, hint } = notFound ? (creating ? CREATE_NOT_FOUND : POLL_NOT_FOUND) : describeError(error);
  const requestId = error instanceof ApiError ? error.requestId : null;
  return (
    <div className="state state--error" role="alert">
      <p className="state__title">{title}</p>
      <p className="state__hint">{hint}</p>
      {!notFound && (
        <p className="state__hint">
          Сервер не сообщил номер идущего анализа, поэтому показать его ход здесь нельзя. Дождитесь завершения и
          проверьте снова или обновите страницу.
        </p>
      )}
      {requestId && <p className="state__meta">Код запроса для команды: {requestId}</p>}
      <div className="state__actions">
        <button type="button" className="button button--secondary" onClick={onRetry}>
          {notFound ? 'Повторить' : 'Проверить снова'}
        </button>
        {!notFound && (
          <button type="button" className="button button--secondary" onClick={() => window.location.reload()}>
            Обновить страницу
          </button>
        )}
      </div>
    </div>
  );
}

/** If the status and the insight disagree, show the less trustworthy mode. */
function worstMode(a: LlmMode, b: LlmMode): LlmMode {
  if (a === 'mock' || b === 'mock') return 'mock';
  if (a === 'replay' || b === 'replay') return 'replay';
  return 'live';
}

function AnalysisProgress({ state }: { state: AnalysisState | null }) {
  const steps = progressSteps(state);
  const current = state ? steps.indexOf(state) : -1;
  return (
    <div className="analysis__progress" role="status" aria-live="polite">
      <p>
        <span className="state__spinner" aria-hidden="true" />{' '}
        {state ? `Анализ выполняется: ${ANALYSIS_STATE_LABELS[state].toLowerCase()}` : 'Отправляем запрос на анализ…'}
      </p>
      <ol className="analysis__steps">
        {steps.map((step, index) => (
          <li
            key={step}
            className={index < current ? 'is-done' : index === current ? 'is-current' : undefined}
            aria-current={index === current ? 'step' : undefined}
          >
            {ANALYSIS_STATE_LABELS[step]}
          </li>
        ))}
      </ol>
    </div>
  );
}

/** Before the run: the server mode from /capabilities; the result's llm_mode stays the truth after it. */
function AnalysisIntro({
  mode,
  execution,
  onStart,
}: {
  mode: ApiMode;
  execution: AnalysisExecutionMode | null;
  onStart: () => void;
}) {
  return (
    <div className="analysis__intro">
      <ul className="analysis__promise" aria-label="Что будет в анализе">
        <li>
          <Icon name="alert" size={18} /> Риски
        </li>
        <li>
          <Icon name="spark" size={18} /> Возможности
        </li>
        <li>
          <Icon name="check" size={18} /> Что можно сделать
        </li>
      </ul>
      <p className="muted">
        Анализ ищет в новости риски и возможности для этой компании и отделяет подтверждённые факты от гипотез.
        {mode === 'fixtures' && ' В режиме фикстур ответ синтетический: настоящий AI не вызывается.'}
      </p>
      <AnalysisModeHint execution={execution} />
      {execution !== 'disabled' && (
        <button type="button" className="button button--primary" onClick={onStart}>
          Запустить анализ
        </button>
      )}
    </div>
  );
}

/** null means the server did not say: neutral text, never a guessed mode. */
function AnalysisModeHint({ execution }: { execution: AnalysisExecutionMode | null }) {
  switch (execution) {
    case 'mock':
      return (
        <p className="notice notice--strong" role="note">
          <strong>Демонстрационный режим MOCK. Настоящая AI-модель не вызывается.</strong>
        </p>
      );
    case 'disabled':
      return (
        <p className="notice notice--strong" role="note">
          <strong>AI-анализ сейчас отключён.</strong>
        </p>
      );
    case 'live':
      return null;
    default:
      return <p className="muted">Режим работы (Live AI или демонстрационный) будет указан в результате анализа.</p>;
  }
}

function LlmModeNotice({ mode }: { mode: LlmMode }) {
  if (mode === 'live')
    return (
      <p className="insight__mode">
        <span className="badge">Ответ сгенерирован AI</span>
      </p>
    );
  return (
    <div className="notice notice--strong" role="note">
      <span className="badge badge--hypothesis">{mode === 'mock' ? 'MOCK' : 'REPLAY'}</span>{' '}
      {mode === 'mock' ? (
        <>
          <strong>Демонстрационный ответ (mock), не настоящий AI.</strong> Модель не вызывалась, выводы ниже
          синтетические и служат только для показа интерфейса.
        </>
      ) : (
        <>
          <strong>Записанный ответ (replay), не новая генерация AI.</strong> Показан заранее сохранённый результат.
        </>
      )}
    </div>
  );
}

type InsightGroup = { key: 'risks' | 'opportunities' | 'actions'; title: string; empty: string; icon: IconName };

const INSIGHT_GROUPS: InsightGroup[] = [
  { key: 'risks', title: 'Риски', empty: 'Риски не выявлены.', icon: 'alert' },
  { key: 'opportunities', title: 'Возможности', empty: 'Возможности не выявлены.', icon: 'spark' },
  { key: 'actions', title: 'Возможные действия', empty: 'Действия не предложены.', icon: 'check' },
];

function InsightView({ insight, llmMode }: { insight: BusinessInsight; llmMode: LlmMode }) {
  const claims = new Map(insight.claims.map((claim) => [claim.claim_id, claim]));
  const items = {
    risks: insight.risks,
    opportunities: insight.opportunities,
    actions: insight.possible_actions,
  };

  return (
    <div className="insight">
      <LlmModeNotice mode={llmMode} />

      {/* The answer first: what happened and why it matters to this company. */}
      <div className="insight__summary">
        <section className="insight__section">
          <h3>Суть события</h3>
          <EvidenceItem item={insight.event_summary} claims={claims} />
        </section>
        <section className="insight__section">
          <h3>Почему это важно компании</h3>
          <EvidenceItem item={insight.why_relevant} claims={claims} />
        </section>
      </div>

      <div className="insight__grid">
        {INSIGHT_GROUPS.map((group) => (
          <section key={group.key} className={`insight__card insight__card--${group.key}`}>
            <h3>
              <span className="insight__card-icon" aria-hidden="true">
                <Icon name={group.icon} size={18} />
              </span>
              {group.title}
              {items[group.key].length > 0 && <span className="insight__count">{items[group.key].length}</span>}
            </h3>
            {items[group.key].length === 0 ? (
              <p className="muted">{group.empty}</p>
            ) : (
              <ul className="insight__items">
                {items[group.key].map((item) => (
                  <li key={item.item_id}>
                    <EvidenceItem item={item} claims={claims} />
                  </li>
                ))}
              </ul>
            )}
          </section>
        ))}
      </div>

      <BankPositionCard
        position={insight.bank_position}
        claims={claims}
        generatedAt={insight.generated_at}
        llmMode={llmMode}
      />

      {insight.limitations.length > 0 && (
        <section className="insight__section insight__limits">
          <h3>Ограничения анализа</h3>
          <ul>
            {insight.limitations.map((text, index) => (
              <li key={index}>{text}</li>
            ))}
          </ul>
        </section>
      )}

      <footer className="insight__footer">
        <p className="disclaimer" role="note">
          <strong>{INVESTMENT_DISCLAIMER}</strong> Выводы помогают оценить событие, решения компания принимает сама.
        </p>
        <p className="insight__legend">
          «Факт» — подтверждено источниками. «Гипотеза AI» — предположение модели; источники у неё — основания, а не
          доказательство последствий. Сформировано {formatDateTime(insight.generated_at)}.
        </p>
      </footer>
    </div>
  );
}

function EpistemicLabel({ status }: { status: EvidenceLinkedItem['epistemic_status'] }) {
  return status === 'supported' ? (
    <span className="badge badge--fact">Факт</span>
  ) : (
    <span className="badge badge--hypothesis">Гипотеза AI</span>
  );
}

function EvidenceItem({ item, claims }: { item: EvidenceLinkedItem; claims: Map<string, Claim> }) {
  const itemClaims = item.claim_ids.map((id) => claims.get(id)).filter((c): c is Claim => Boolean(c));
  return (
    <div className={`evidence evidence--${item.epistemic_status}`}>
      <p className="evidence__text">
        <EpistemicLabel status={item.epistemic_status} /> {item.text}
      </p>
      <SourceRefs refs={item.source_refs} compact />
      {itemClaims.length > 0 && (
        <details className="evidence__claims">
          <summary>Обоснование ({itemClaims.length})</summary>
          <ul>
            {itemClaims.map((claim) => (
              <li key={claim.claim_id}>
                <span className="muted">{CLAIM_KIND_LABELS[claim.kind] ?? 'Утверждение'}:</span> {claim.text}
                {claim.uncertainty && <p className="evidence__uncertainty">Неопределённость: {claim.uncertainty}</p>}
                <SourceRefs refs={claim.source_refs} />
              </li>
            ))}
          </ul>
        </details>
      )}
    </div>
  );
}

type EvidenceResult =
  | { id: string; evidence: BankEvidence }
  | { id: string; error: unknown }
  /** The server answered with a fragment whose evidence_id differs from the requested one. */
  | { id: string; mismatch: true };

/**
 * `supported` is shown as a bank position only when every BankEvidence was loaded and is
 * `reviewed` (ARCHITECTURE v0.2.1); otherwise the card says the confirmation is insufficient.
 */
function BankPositionCard({
  position,
  claims,
  generatedAt,
  llmMode,
}: {
  position: BankPosition;
  claims: Map<string, Claim>;
  generatedAt: string;
  llmMode: LlmMode;
}) {
  const evidenceKey = position.status === 'supported' ? position.evidence_ids.join('\n') : '';
  const { state } = useApi(
    (signal) =>
      Promise.all(
        position.evidence_ids.map((id) =>
          api.getBankEvidence(id, signal).then(
            (evidence): EvidenceResult => (evidence.evidence_id === id ? { id, evidence } : { id, mismatch: true }),
            (error: unknown): EvidenceResult => ({ id, error }),
          ),
        ),
      ),
    [evidenceKey],
  );

  let body;
  if (position.status === 'not_found') {
    // No score or opinion is invented in the bank's name when nothing confirms it.
    body = (
      <>
        {/* Exact wording from DATA_CONTRACTS (BankPosition): never claim the bank has no position at all. */}
        <p>Подтверждённая позиция банка по этому событию не найдена.</p>
        {llmMode === 'mock' && (
          <p className="muted">В демонстрационном режиме поиск по банковским материалам не выполнялся.</p>
        )}
      </>
    );
  } else if (state.status !== 'success') {
    // useApi never fails here: every evidence error is kept per item.
    body = <LoadingState label="Проверяем источники позиции банка…" />;
  } else {
    const results = state.data;
    const confirmed =
      results.length > 0 && results.every((r) => 'evidence' in r && r.evidence.review_status === 'reviewed');
    body = confirmed ? (
      <ConfirmedBankPosition
        position={position}
        claims={claims}
        evidence={results.map((r) => (r as { evidence: BankEvidence }).evidence)}
        generatedAt={generatedAt}
      />
    ) : (
      <UnconfirmedBankPosition results={results} />
    );
  }

  return (
    <section className="insight__section bank-position" aria-labelledby="bank-position-title">
      <h3 id="bank-position-title">Позиция Альфа-Банка</h3>
      {body}
    </section>
  );
}

const documentDateLabel = (date: string | null) =>
  date
    ? new Intl.DateTimeFormat('ru-RU', { day: 'numeric', month: 'long', year: 'numeric', timeZone: 'UTC' }).format(
        new Date(`${date}T00:00:00Z`),
      )
    : 'дата неизвестна';

function ConfirmedBankPosition({
  position,
  claims,
  evidence,
  generatedAt,
}: {
  position: BankPosition;
  claims: Map<string, Claim>;
  evidence: BankEvidence[];
  generatedAt: string;
}) {
  const bankClaims = position.claim_ids.map((id) => claims.get(id)).filter((c): c is Claim => Boolean(c));
  const historical = evidence.some((e) => e.document_date !== null && isHistorical(e.document_date, generatedAt));
  const undated = evidence.some((e) => e.document_date === null);
  const dates = [...new Set(evidence.map((e) => documentDateLabel(e.document_date)))].join(', ');
  return (
    <>
      <p className="bank-position__label">
        {historical && <span className="badge badge--hypothesis">Историческая аналитика</span>} Цитата из материала
        Альфа-Банка (дата документа: {dates})
      </p>
      {historical && (
        <p className="evidence__uncertainty">
          Материал старше {HISTORICAL_AFTER_MONTHS} месяцев на дату анализа: это историческое суждение, а не текущая
          позиция банка.
        </p>
      )}
      {!historical && undated && (
        <p className="evidence__uncertainty">
          Дата документа неизвестна: актуальность позиции не подтверждена.
        </p>
      )}
      {position.summary && <p>{position.summary}</p>}
      {bankClaims.map((claim) => (
        <div key={claim.claim_id}>
          <p className="muted">
            {claim.text}
            {claim.uncertainty && ` (неопределённость: ${claim.uncertainty})`}
          </p>
          <SourceRefs refs={claim.source_refs} />
        </div>
      ))}
      <ul className="bank-position__evidence">
        {evidence.map((e) => (
          <li key={e.evidence_id}>
            <strong>{e.document_title}</strong>
            <span className="muted">
              {' '}
              · стр. {e.page_number} · {documentDateLabel(e.document_date)}
            </span>
          </li>
        ))}
      </ul>
    </>
  );
}

const REVIEW_STATUS_NOTES: Record<Exclude<BankEvidence['review_status'], 'reviewed'>, string> = {
  unreviewed: 'фрагмент ещё не проверен',
  rejected: 'фрагмент отклонён при проверке',
};

function UnconfirmedBankPosition({ results }: { results: EvidenceResult[] }) {
  return (
    <>
      <p>
        <strong>Недостаточно подтверждения.</strong> Сервер указал позицию банка, но не все её источники проверены,
        поэтому она не показывается как подтверждённая позиция банка.
      </p>
      {results.length === 0 ? (
        <p className="muted">Источники позиции не указаны.</p>
      ) : (
        <ul className="bank-position__evidence">
          {results.map((r) => (
            <li key={r.id}>
              {'evidence' in r ? (
                <>
                  <strong>{r.evidence.document_title}</strong>
                  <span className="muted">
                    {' '}
                    · стр. {r.evidence.page_number} · {documentDateLabel(r.evidence.document_date)}
                  </span>
                  {r.evidence.review_status !== 'reviewed' && (
                    <span className="evidence__uncertainty"> — {REVIEW_STATUS_NOTES[r.evidence.review_status]}</span>
                  )}
                </>
              ) : 'mismatch' in r ? (
                <span className="muted">Сервер вернул другой источник вместо запрошенного</span>
              ) : (
                <span className="muted">
                  Не удалось загрузить источник: {describeError(r.error).title.toLowerCase()}
                </span>
              )}
            </li>
          ))}
        </ul>
      )}
    </>
  );
}
