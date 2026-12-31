import { type FormEvent, useEffect, useRef, useState } from 'react';
import { ApiError, api } from '../api';
import { CLAIM_KIND_LABELS, QUESTION_FAILURE_REASONS } from '../api/dictionaries';
import type { AnalysisExecutionMode, BusinessInsight, Claim, QuestionStatus } from '../api/types';
import type { ApiMode } from '../config';
import { SourceRefs } from './SourceDrawer';
import { ErrorState, describeError } from './States';

/** Same limit as CreateQuestion on the backend (API_CONTRACTS: change only together). */
export const QUESTION_MAX_LENGTH = 2000;
export const QUESTION_POLL_INTERVAL_MS = 1500;
const HIGHLIGHT_MS = 2000;
/** First sentence of every answer built by the backend (questions/answer.py LEAD): change only together. */
export const ANSWER_LEAD = 'Ответ составлен из утверждений анализа, которые AI выбрал как относящиеся к вопросу:';

/**
 * The backend answer is the lead plus one sentence per claim, each ending in « [n].» with n = 1…count,
 * and anything in the claim texts that looks like a reference is already neutralised there. Returns those
 * sentences, in order, or null when the answer has any other shape: then the answer is shown as it came.
 */
export function splitStructuredAnswer(answer: string, count: number): string[] | null {
  if (count === 0 || !answer.startsWith(ANSWER_LEAD)) return null;
  const parts = answer
    .slice(ANSWER_LEAD.length)
    .trim()
    .split(/\s*\[(\d{1,3})\]\.(?:\s+|$)/);
  if (parts.length !== 2 * count + 1 || parts[parts.length - 1] !== '') return null;
  const sentences: string[] = [];
  for (let i = 0; i < count; i += 1) {
    const text = parts[2 * i]!.trim();
    if (!text || parts[2 * i + 1] !== String(i + 1)) return null;
    sentences.push(text);
  }
  return sentences;
}

/** Texts for refusals of POST/GET /analyses/{id}/questions; other codes fall back to describeError. */
const QUESTION_ERROR_TEXTS: Record<string, { title: string; hint: string }> = {
  analysis_not_completed: {
    title: 'Анализ ещё не готов',
    hint: 'Уточнить можно только завершённый анализ. Дождитесь результата и задайте вопрос снова.',
  },
  analysis_execution_disabled: {
    title: 'AI-ответы сейчас выключены',
    hint: 'На вопросы отвечает только настоящая модель AI (режим live), заглушек нет. Сервер сейчас работает без неё, вопрос не принят.',
  },
  question_queue_full: {
    title: 'Очередь вопросов заполнена',
    hint: 'Сервер уже отвечает на максимум вопросов. Повторите через минуту.',
  },
  analysis_access_denied: {
    title: 'Нет доступа к анализу',
    hint: 'Этот анализ запущен под другой демо-ролью. Запустите анализ заново под текущей ролью.',
  },
  validation_error: {
    title: 'Вопрос не принят',
    hint: `Вопрос должен быть непустым и не длиннее ${QUESTION_MAX_LENGTH} символов.`,
  },
};

function describeQuestionError(error: unknown) {
  if (error instanceof ApiError) {
    const known = QUESTION_ERROR_TEXTS[error.code];
    if (known) return known;
    if (error.status === 404) {
      return { title: 'Анализ не найден', hint: 'Сервер больше не отдаёт этот анализ. Запустите анализ заново.' };
    }
  }
  return describeError(error);
}

/** A refusal by the server is final; only a lost connection or a temporary 5xx is worth repeating. */
const retryable = (error: unknown) =>
  !(error instanceof ApiError) || (error.status >= 500 && error.code !== 'analysis_execution_disabled');

type Entry =
  | { phase: 'sending'; key: string; question: string }
  | { phase: 'waiting' | 'done'; key: string; status: QuestionStatus }
  /** The request itself failed; `status` is set when the server had already accepted the question. */
  | { phase: 'error'; key: string; question: string; status: QuestionStatus | null; error: unknown };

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

export interface AnalysisQuestionsProps {
  analysisId: string;
  insight: BusinessInsight;
  mode: ApiMode;
  /** Server mode from /capabilities; null while unknown (loading or error): then the form stays open. */
  execution?: AnalysisExecutionMode | null;
  pollIntervalMs?: number;
}

/** «Уточнить у AI»: a follow-up question answered only from this analysis' claims. */
export function AnalysisQuestions({
  analysisId,
  insight,
  mode,
  execution = null,
  pollIntervalMs = QUESTION_POLL_INTERVAL_MS,
}: AnalysisQuestionsProps) {
  const [draft, setDraft] = useState('');
  const [entries, setEntries] = useState<Entry[]>([]);
  const controllerRef = useRef<AbortController | null>(null);
  const seqRef = useRef(0);

  useEffect(() => {
    setEntries([]);
    return () => controllerRef.current?.abort();
  }, [analysisId]);

  const busy = entries.some((e) => e.phase === 'sending' || e.phase === 'waiting');
  const trimmed = draft.trim();
  const tooLong = draft.length > QUESTION_MAX_LENGTH;
  // Only a live server answers questions; the server would refuse with 503, so say it before asking.
  // Fixtures answer locally with a marked synthetic text, so their «mock» does not close the form.
  const disabled = mode !== 'fixtures' && (execution === 'mock' || execution === 'disabled');

  const update = (key: string, entry: Entry) => setEntries((list) => list.map((e) => (e.key === key ? entry : e)));

  async function run(key: string, question: string, existing: QuestionStatus | null) {
    controllerRef.current?.abort();
    const controller = new AbortController();
    controllerRef.current = controller;
    const { signal } = controller;
    let status = existing;
    try {
      status = status
        ? await api.getQuestion(analysisId, status.question_id, signal)
        : await api.askQuestion(analysisId, { question }, signal);
      while (status.status !== 'completed' && status.status !== 'failed') {
        update(key, { phase: 'waiting', key, status });
        await wait(pollIntervalMs, signal);
        status = await api.getQuestion(analysisId, status.question_id, signal);
      }
      if (signal.aborted) return;
      update(key, { phase: 'done', key, status });
    } catch (error) {
      if (signal.aborted) return;
      update(key, { phase: 'error', key, question, status, error });
    }
  }

  function submit(event: FormEvent) {
    event.preventDefault();
    if (!trimmed || tooLong || busy || disabled) return;
    seqRef.current += 1;
    const key = `q${seqRef.current}`;
    setEntries((list) => [...list, { phase: 'sending', key, question: trimmed }]);
    setDraft('');
    void run(key, trimmed, null);
  }

  return (
    <section className="insight__section questions" aria-labelledby="questions-title">
      <h3 id="questions-title">Уточнить у AI</h3>
      <p className="muted">
        AI ответит только по утверждениям этого анализа и сошлётся на них. Новых данных о компании он не ищет.
        {mode === 'fixtures' && ' В режиме фикстур ответ синтетический: настоящий AI не вызывается.'}
      </p>

      {entries.length > 0 && (
        <ol className="questions__list">
          {entries.map((entry) => (
            <li key={entry.key} className="questions__item">
              <QuestionEntry
                entry={entry}
                insight={insight}
                mode={mode}
                onRetry={(e) => {
                  update(e.key, { phase: 'sending', key: e.key, question: e.question });
                  void run(e.key, e.question, e.status);
                }}
              />
            </li>
          ))}
        </ol>
      )}

      {disabled && (
        <div className="state" role="status">
          <p className="state__title">{QUESTION_ERROR_TEXTS.analysis_execution_disabled!.title}</p>
          <p className="state__hint">
            На вопросы отвечает только настоящая модель AI (режим live), заглушек нет. Сервер сейчас работает без неё,
            поэтому задать вопрос нельзя.
          </p>
        </div>
      )}

      <form className="questions__form" onSubmit={submit}>
        <label htmlFor="question-input" className="questions__label">
          Ваш вопрос
        </label>
        <textarea
          id="question-input"
          className="questions__input"
          rows={3}
          value={draft}
          onChange={(event) => setDraft(event.target.value)}
          placeholder="Например: какие условия финансирования стоит проверить в первую очередь?"
          aria-describedby="question-counter"
          aria-invalid={tooLong || undefined}
          disabled={disabled}
        />
        <div className="questions__actions">
          <span id="question-counter" className={tooLong ? 'questions__counter is-over' : 'questions__counter'}>
            {draft.length} / {QUESTION_MAX_LENGTH}
          </span>
          <button type="submit" className="button button--primary" disabled={!trimmed || tooLong || busy || disabled}>
            {busy ? 'AI отвечает…' : 'Спросить'}
          </button>
        </div>
      </form>
    </section>
  );
}

function QuestionEntry({
  entry,
  insight,
  mode,
  onRetry,
}: {
  entry: Entry;
  insight: BusinessInsight;
  mode: ApiMode;
  onRetry: (entry: Extract<Entry, { phase: 'error' }>) => void;
}) {
  const question = entry.phase === 'sending' || entry.phase === 'error' ? entry.question : entry.status.question;
  const refusal = entry.phase === 'done' && entry.status.error?.code === 'insufficient_context';
  return (
    <>
      <p className="questions__question">
        <span className="visually-hidden">Вопрос: </span>
        {question}
      </p>
      {entry.phase === 'sending' && (
        <p className="questions__progress" role="status">
          <span className="state__spinner" aria-hidden="true" /> Отправляем вопрос…
        </p>
      )}
      {entry.phase === 'waiting' && (
        <p className="questions__progress" role="status">
          <span className="state__spinner" aria-hidden="true" />{' '}
          {entry.status.status === 'queued' ? 'Вопрос в очереди…' : 'AI готовит ответ по данным анализа…'}
        </p>
      )}
      {entry.phase === 'error' && (
        <ErrorState
          error={entry.error}
          describe={describeQuestionError}
          onRetry={retryable(entry.error) ? () => onRetry(entry) : undefined}
        />
      )}
      {entry.phase === 'done' && entry.status.status === 'failed' && (
        // An empty selection is an honest refusal, not a breakdown: it looks neutral.
        <div
          className={refusal ? 'state questions__refusal' : 'state state--error'}
          role={refusal ? 'status' : 'alert'}
        >
          <p className="state__title">{refusal ? 'Ответа по данным анализа нет' : 'AI не ответил'}</p>
          <p className="state__hint">
            {entry.status.error
              ? (QUESTION_FAILURE_REASONS[entry.status.error.code] ?? entry.status.error.message)
              : 'Сервер не сообщил причину ошибки.'}
          </p>
        </div>
      )}
      {entry.phase === 'done' && entry.status.status === 'completed' && (
        <QuestionAnswer status={entry.status} insight={insight} mode={mode} />
      )}
    </>
  );
}

function QuestionAnswer({
  status,
  insight,
  mode,
}: {
  status: QuestionStatus;
  insight: BusinessInsight;
  mode: ApiMode;
}) {
  const [highlighted, setHighlighted] = useState<number | null>(null);
  const claims = new Map(insight.claims.map((claim) => [claim.claim_id, claim]));
  // Only references to claims of this very analysis are shown; others are never invented.
  const refs = status.claim_refs.map((id) => claims.get(id) ?? null);
  const answer = status.answer ?? '';
  // The backend answers only via a live LLM; synthetic text exists only in the frontend fixtures.
  const isFixture = mode === 'fixtures';
  const anchor = (index: number) => `question-${status.question_id}-claim-${index}`;

  useEffect(() => {
    if (highlighted === null) return;
    const timer = setTimeout(() => setHighlighted(null), HIGHLIGHT_MS);
    return () => clearTimeout(timer);
  }, [highlighted]);

  function focusClaim(index: number) {
    document.getElementById(anchor(index))?.scrollIntoView?.({ behavior: 'smooth', block: 'nearest' });
    setHighlighted(index);
  }

  // When the answer is the backend's lead plus one sentence per claim, the list shows those very sentences
  // (the server's validated text) and nothing is repeated; any other answer is shown as it came.
  const sentences = refs.every(Boolean) ? splitStructuredAnswer(answer, refs.length) : null;
  const structured = sentences !== null;
  const parts = answer.split(/(\[\d{1,3}\])/);
  return (
    <div className="questions__answer">
      <p className="questions__mode">
        <span className="questions__avatar" aria-hidden="true">
          AI
        </span>
        {isFixture ? (
          <span className="badge badge--hypothesis">ФИКСТУРА · синтетический ответ, AI не вызывался</span>
        ) : (
          <span className="questions__by">Ответ AI по данным анализа</span>
        )}
      </p>
      {structured ? (
        <p className="questions__lead">AI выбрал из анализа {claimsLabel(refs.length)}, относящиеся к вопросу:</p>
      ) : (
        <p className="questions__text">
          {parts.map((part, i) => {
            const match = /^\[(\d{1,3})\]$/.exec(part);
            const index = match ? Number(match[1]) : 0;
            if (!match || index < 1 || index > refs.length || !refs[index - 1]) return <span key={i}>{part}</span>;
            return (
              <button
                key={i}
                type="button"
                className="questions__ref"
                onClick={() => focusClaim(index)}
                aria-label={`Утверждение ${index}`}
              >
                {index}
              </button>
            );
          })}
        </p>
      )}
      {refs.length > 0 && (
        <div className="questions__claims">
          {!structured && <p className="questions__claims-title">На что опирается ответ:</p>}
          <ol>
            {refs.map((claim, i) => (
              <li
                key={status.claim_refs[i]}
                id={anchor(i + 1)}
                className={highlighted === i + 1 ? 'questions__claim is-highlighted' : 'questions__claim'}
              >
                <span className="questions__claim-number" aria-hidden="true">
                  {i + 1}
                </span>
                {claim ? (
                  <ClaimLine claim={claim} sentence={sentences?.[i] ?? null} />
                ) : (
                  <span className="muted">Утверждение не найдено в анализе</span>
                )}
              </li>
            ))}
          </ol>
        </div>
      )}
      <p className="questions__note">
        Ответ AI на основе фактов анализа, проверьте по источникам. Не является инвестиционной рекомендацией.
      </p>
    </div>
  );
}

/** «1 утверждение», «2 утверждения», «5 утверждений». */
function claimsLabel(count: number): string {
  const n = count % 100;
  const last = n % 10;
  const word =
    n > 10 && n < 20
      ? 'утверждений'
      : last === 1
        ? 'утверждение'
        : last >= 2 && last <= 4
          ? 'утверждения'
          : 'утверждений';
  return `${count} ${word}`;
}

/** The server writes «Гипотеза: » before a hypothesis; the badge says it here, so the word is not doubled. */
const HYPOTHESIS_LABEL = /^гипотеза:\s*/i;

/**
 * `sentence` is the server's sentence for this claim (text, label and uncertainty already in it);
 * without it the claim is shown from the analysis itself.
 */
function ClaimLine({ claim, sentence }: { claim: Claim; sentence: string | null }) {
  // A hypothesis never looks like a fact; bank material is neither.
  const hypothesis = claim.kind === 'ai_hypothesis';
  const tone = hypothesis ? ' badge--hypothesis' : claim.kind === 'bank_analysis' ? '' : ' badge--fact';
  return (
    <span className="questions__claim-body">
      <span className={`badge${tone}`}>
        {CLAIM_KIND_LABELS[claim.kind] ?? 'Утверждение'}
        <span className="visually-hidden">:</span>
      </span>{' '}
      <span className="questions__claim-text">
        {sentence === null ? claim.text : hypothesis ? sentence.replace(HYPOTHESIS_LABEL, '') : sentence}
      </span>
      {sentence === null && claim.uncertainty && (
        <span className="questions__claim-uncertainty">Неопределённость: {claim.uncertainty}</span>
      )}
      <SourceRefs refs={claim.source_refs} compact />
    </span>
  );
}
