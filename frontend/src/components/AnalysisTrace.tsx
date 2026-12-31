import { useState } from 'react';
import { api } from '../api';
import { TRACE_PHASE_LABELS, TRACE_STATUS_LABELS } from '../api/dictionaries';
import type { AgentTrace } from '../api/types';
import { formatDateTime } from '../format';
import { useApi } from '../hooks/useApi';
import { SourceRefs } from './SourceDrawer';
import { LoadingState } from './States';

/** Human names for the agent's tools; an unknown tool keeps its technical name rather than a guessed label. */
const TOOL_LABELS = new Map<string, string>(
  Object.entries({
    get_graph_links: 'Связи компании в графе платежей',
    search_bank_analytics: 'Поиск в материалах Альфа-Банка',
    check_evidence: 'Проверка источников',
    llm_complete: 'Запрос к модели AI',
    self_review: 'Самопроверка вывода AI',
    verify_live_insight: 'Проверка вывода на сервере',
    verify_mock_insight: 'Проверка синтетического вывода',
    get_company_profile: 'Профиль компании',
  }),
);

/** «Как получен вывод»: the server trace of a finished analysis, loaded on first open. */
export function AnalysisTrace({ analysisId }: { analysisId: string }) {
  const [opened, setOpened] = useState(false);
  return (
    <details className="trace" onToggle={(event) => event.currentTarget.open && setOpened(true)}>
      <summary>Как получен вывод</summary>
      {opened && <TraceSteps analysisId={analysisId} />}
    </details>
  );
}

function TraceSteps({ analysisId }: { analysisId: string }) {
  const { state, retry } = useApi((signal) => api.getAnalysisTrace(analysisId, signal), [analysisId]);
  if (state.status === 'loading') return <LoadingState label="Загружаем ход анализа…" />;
  if (state.status === 'error') {
    // The trace is secondary: its failure must not hide the insight above.
    return (
      <div className="state state--empty" role="alert">
        <p className="state__title">Ход анализа недоступен</p>
        <p className="state__hint">Сервер не вернул шаги анализа. Сам вывод выше от этого не меняется.</p>
        <button type="button" className="button button--secondary" onClick={retry}>
          Повторить
        </button>
      </div>
    );
  }
  const steps = [...state.data.items].sort((a, b) => a.step_index - b.step_index);
  if (steps.length === 0) return <p className="muted">Сервер не передал шагов анализа.</p>;
  return (
    <ol className="trace__steps">
      {steps.map((step) => (
        <li key={step.trace_id} className={`trace__step trace__step--${step.status}`}>
          <TraceStep step={step} />
        </li>
      ))}
    </ol>
  );
}

function TraceStep({ step }: { step: AgentTrace }) {
  return (
    <>
      <p className="trace__head">
        <strong>{TRACE_PHASE_LABELS[step.phase] ?? 'Шаг'}</strong>
        {step.tool_name && (
          <>
            {' · '}
            {TOOL_LABELS.has(step.tool_name) ? (
              <span title={step.tool_name}>{TOOL_LABELS.get(step.tool_name)}</span>
            ) : (
              <code>{step.tool_name}</code>
            )}
          </>
        )}
        {' · '}
        <span className="muted">{TRACE_STATUS_LABELS[step.status] ?? 'статус неизвестен'}</span>
      </p>
      <p className="trace__summary">{step.summary}</p>
      <p className="news-card__meta">
        Начат {formatDateTime(step.started_at)}
        {step.finished_at
          ? ` · завершён ${formatDateTime(step.finished_at)}`
          : step.status === 'started'
            ? ' · ещё выполняется'
            : ' · не завершён'}
        {step.error_code && ` · код ошибки: ${step.error_code}`}
      </p>
      <SourceRefs refs={step.source_refs} />
    </>
  );
}
