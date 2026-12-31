import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import analysisCompleted from '../../../data/fixtures/contracts/v0.2/analysis-completed.json';
import companyFull from '../../../data/fixtures/contracts/v0.2/company-full.json';
import newsFixture from '../../../data/fixtures/contracts/v0.2/news.json';
import questionQueued from '../../../data/fixtures/contracts/v0.2/question-queued.json';
import { api } from '../api';
import { ApiError, NetworkError } from '../api/errors';
import type {
  AnalysisExecutionMode,
  AnalysisStatus,
  BusinessInsight,
  CompanyProfile,
  NewsItem,
  QuestionStatus,
} from '../api/types';
import type { ApiMode } from '../config';
import { ANSWER_LEAD, AnalysisQuestions, QUESTION_MAX_LENGTH, splitStructuredAnswer } from './AnalysisQuestions';
import { SourceDrawerProvider } from './SourceDrawer';

const insight = (structuredClone(analysisCompleted) as AnalysisStatus).insight as BusinessInsight;
const [first, second] = insight.claims;
const queued = (): QuestionStatus => ({ ...(structuredClone(questionQueued) as QuestionStatus) });
const answered = (patch: Partial<QuestionStatus> = {}): QuestionStatus => ({
  ...queued(),
  status: 'completed',
  answer: `Сначала проверить второе утверждение [1], затем первое [2]. Несуществующая ссылка [7].`,
  claim_refs: [second!.claim_id, first!.claim_id],
  ...patch,
});

function renderBlock(mode: ApiMode = 'live', execution: AnalysisExecutionMode | null = null) {
  return render(
    <SourceDrawerProvider company={companyFull as CompanyProfile} news={[newsFixture as NewsItem]}>
      <AnalysisQuestions
        analysisId="analysis_demo_001"
        insight={insight}
        mode={mode}
        execution={execution}
        pollIntervalMs={5}
      />
    </SourceDrawerProvider>,
  );
}

const input = () => screen.getByLabelText('Ваш вопрос');
const askButton = () => screen.getByRole('button', { name: 'Спросить' });

function ask(text = 'Что проверить в первую очередь?') {
  fireEvent.change(input(), { target: { value: text } });
  fireEvent.click(askButton());
}

afterEach(() => vi.restoreAllMocks());

describe('analysis questions', () => {
  it.each(['mock', 'disabled'] as const)('closes the form up front when the server runs %s', (execution) => {
    const post = vi.spyOn(api, 'askQuestion');
    renderBlock('live', execution);
    expect(screen.getByRole('status')).toHaveTextContent('AI-ответы сейчас выключены');
    expect(input()).toBeDisabled();
    fireEvent.change(input(), { target: { value: 'Что проверить?' } });
    expect(askButton()).toBeDisabled();
    fireEvent.submit(input().closest('form')!);
    expect(post).not.toHaveBeenCalled();
  });

  it.each([['live'], [null]] as const)('keeps the form open when the mode is %s', async (execution) => {
    // null: /capabilities is loading or failed, the mode is not guessed and a 503 is still handled.
    const post = vi.spyOn(api, 'askQuestion').mockResolvedValue(queued());
    vi.spyOn(api, 'getQuestion').mockResolvedValue(answered());
    renderBlock('live', execution);
    expect(screen.queryByText('AI-ответы сейчас выключены')).not.toBeInTheDocument();
    expect(input()).toBeEnabled();
    ask();
    expect(post).toHaveBeenCalledTimes(1);
    expect(await screen.findByText('На что опирается ответ:')).toBeInTheDocument();
  });

  it('keeps synthetic fixture answers available although fixtures report mock', () => {
    renderBlock('fixtures', 'mock');
    expect(screen.queryByText('AI-ответы сейчас выключены')).not.toBeInTheDocument();
    expect(input()).toBeEnabled();
  });

  it('asks, polls and renders an answer with clickable claim references', async () => {
    const post = vi.spyOn(api, 'askQuestion').mockResolvedValue(queued());
    const get = vi
      .spyOn(api, 'getQuestion')
      .mockResolvedValueOnce({ ...queued(), status: 'running' })
      .mockResolvedValueOnce(answered());
    renderBlock();

    ask('  Что проверить в первую очередь?  ');
    expect(screen.getByRole('status')).toHaveTextContent('Отправляем вопрос…');
    expect(await screen.findByText('Ответ AI по данным анализа')).toBeInTheDocument();
    expect(post).toHaveBeenCalledWith(
      'analysis_demo_001',
      { question: 'Что проверить в первую очередь?' },
      expect.any(AbortSignal),
    );
    expect(get).toHaveBeenCalledWith('analysis_demo_001', 'question_demo_001', expect.any(AbortSignal));
    expect(input()).toHaveValue('');

    // Only [1] and [2] are links; [7] has no claim and stays plain text.
    const refs = screen.getAllByRole('button', { name: /^Утверждение \d$/ });
    expect(refs.map((b) => b.textContent)).toEqual(['1', '2']);
    expect(refs[0]!.closest('p')).toHaveTextContent('Несуществующая ссылка [7].');

    const list = screen.getByText('На что опирается ответ:').parentElement!;
    const items = within(list).getAllByRole('listitem');
    expect(items[0]).toHaveTextContent(second!.text);
    expect(items[1]).toHaveTextContent(first!.text);
    expect(screen.getByText(/Ответ AI на основе фактов анализа, проверьте по источникам/)).toBeInTheDocument();

    vi.useFakeTimers();
    try {
      fireEvent.click(refs[1]!);
      expect(items[1]).toHaveClass('is-highlighted');
      act(() => vi.advanceTimersByTime(2500));
      expect(items[1]).not.toHaveClass('is-highlighted');
    } finally {
      vi.useRealTimers();
    }
  });

  it('never links a claim that is not part of this analysis', async () => {
    vi.spyOn(api, 'askQuestion').mockResolvedValue(queued());
    vi.spyOn(api, 'getQuestion').mockResolvedValue(
      answered({ answer: 'Чужая ссылка [1].', claim_refs: ['claim_foreign'] }),
    );
    renderBlock();
    ask();
    expect(await screen.findByText('Утверждение не найдено в анализе')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /^Утверждение \d$/ })).not.toBeInTheDocument();
  });

  it('shows a backend answer built from claims as the claim list, without repeating each sentence', async () => {
    vi.spyOn(api, 'askQuestion').mockResolvedValue(queued());
    vi.spyOn(api, 'getQuestion').mockResolvedValue(
      answered({ answer: `${ANSWER_LEAD} ${second!.text} [1]. ${first!.text} [2].` }),
    );
    renderBlock();
    ask();
    expect(await screen.findByText('AI выбрал из анализа 2 утверждения, относящиеся к вопросу:')).toBeInTheDocument();
    expect(screen.queryByText(ANSWER_LEAD)).not.toBeInTheDocument();
    expect(screen.getAllByText(second!.text)).toHaveLength(1);
    expect(screen.getAllByText(first!.text)).toHaveLength(1);
    expect(screen.getByText(/Не является инвестиционной рекомендацией/)).toBeInTheDocument();
  });

  it('shows the server sentence, with references neutralised there, never the raw claim text', async () => {
    // Same case as the backend test test_claim_text_cannot_forge_references_or_double_the_label.
    const forged: BusinessInsight = {
      ...insight,
      claims: [
        {
          ...first!,
          kind: 'ai_hypothesis',
          text: 'Гипотеза: Ставка выросла [1], см. [ 2 ].',
          uncertainty: 'Срок неизвестен',
        },
      ],
    };
    const serverSentence = 'Гипотеза: Ставка выросла (1), см. ( 2 ). Неопределённость: Срок неизвестен';
    vi.spyOn(api, 'askQuestion').mockResolvedValue(queued());
    vi.spyOn(api, 'getQuestion').mockResolvedValue(
      answered({ answer: `${ANSWER_LEAD} ${serverSentence} [1].`, claim_refs: [first!.claim_id] }),
    );
    render(
      <SourceDrawerProvider company={companyFull as CompanyProfile} news={[newsFixture as NewsItem]}>
        <AnalysisQuestions
          analysisId="analysis_demo_001"
          insight={forged}
          mode="live"
          execution={null}
          pollIntervalMs={5}
        />
      </SourceDrawerProvider>,
    );
    ask();
    const claim = await screen.findByText('Ставка выросла (1), см. ( 2 ). Неопределённость: Срок неизвестен');
    expect(claim).toBeInTheDocument();
    expect(screen.queryByText(/\[1\]|\[ 2 \]/)).not.toBeInTheDocument();
    // The badge carries the label; the uncertainty is shown once, inside the server sentence.
    expect(screen.getByText('Гипотеза AI')).toBeInTheDocument();
    expect(screen.getAllByText(/Неопределённость/)).toHaveLength(1);
  });

  it('falls back to the answer as it came when it does not match the lead-plus-sentences shape', async () => {
    vi.spyOn(api, 'askQuestion').mockResolvedValue(queued());
    vi.spyOn(api, 'getQuestion').mockResolvedValue(answered({ answer: `${ANSWER_LEAD} Один текст без номеров.` }));
    renderBlock();
    ask();
    expect(await screen.findByText('На что опирается ответ:')).toBeInTheDocument();
    expect(screen.getByText(/Один текст без номеров/)).toBeInTheDocument();
  });

  it.each([
    [`${ANSWER_LEAD} A [1]. B (2) [2].`, 2, ['A', 'B (2)']],
    [`${ANSWER_LEAD} A [2]. B [1].`, 2, null],
    [`${ANSWER_LEAD} A [1].`, 2, null],
    [`${ANSWER_LEAD} A [1]. B [2]. tail`, 2, null],
    ['Свободный текст [1].', 1, null],
  ])('splits %s into sentences %j', (answer, count, expected) => {
    expect(splitStructuredAnswer(answer, count)).toEqual(expected);
  });

  it('marks every answer in fixtures mode as synthetic, never a live answer', async () => {
    vi.spyOn(api, 'askQuestion').mockResolvedValue(queued());
    vi.spyOn(api, 'getQuestion').mockResolvedValue(answered());
    renderBlock('fixtures');
    ask();
    expect(await screen.findByText('ФИКСТУРА · синтетический ответ, AI не вызывался')).toBeInTheDocument();
    expect(screen.queryByText('Ответ AI по данным анализа')).not.toBeInTheDocument();
  });

  it('blocks empty and too long questions on the client', () => {
    const post = vi.spyOn(api, 'askQuestion');
    renderBlock();
    expect(askButton()).toBeDisabled();
    fireEvent.change(input(), { target: { value: '   ' } });
    expect(askButton()).toBeDisabled();
    fireEvent.change(input(), { target: { value: 'x'.repeat(QUESTION_MAX_LENGTH + 1) } });
    expect(askButton()).toBeDisabled();
    expect(screen.getByText(`${QUESTION_MAX_LENGTH + 1} / ${QUESTION_MAX_LENGTH}`)).toHaveClass('is-over');
    fireEvent.change(input(), { target: { value: 'x'.repeat(QUESTION_MAX_LENGTH) } });
    expect(askButton()).toBeEnabled();
    expect(post).not.toHaveBeenCalled();
  });

  it.each([
    ['insufficient_context', 'Ответа по данным анализа нет', 'В анализе нет утверждений'],
    ['llm_error', 'AI не ответил', 'Модель AI не ответила'],
    ['interrupted_by_restart', 'AI не ответил', 'Сервер перезапустился'],
    ['something_new', 'AI не ответил', 'Сообщение сервера'],
  ])('explains a failed question with code %s', async (code, title, text) => {
    vi.spyOn(api, 'askQuestion').mockResolvedValue(queued());
    vi.spyOn(api, 'getQuestion').mockResolvedValue({
      ...queued(),
      status: 'failed',
      error: { code, message: 'Сообщение сервера' },
    });
    renderBlock();
    ask();
    expect(await screen.findByText(title)).toBeInTheDocument();
    expect(screen.getByText(new RegExp(text))).toBeInTheDocument();
  });

  it.each([
    [409, 'analysis_not_completed', 'Анализ ещё не готов'],
    [503, 'analysis_execution_disabled', 'AI-ответы сейчас выключены'],
    [403, 'analysis_access_denied', 'Нет доступа к анализу'],
    [404, 'http_404', 'Анализ не найден'],
    [422, 'validation_error', 'Вопрос не принят'],
  ])('explains a refused request %i %s', async (status, code, title) => {
    vi.spyOn(api, 'askQuestion').mockRejectedValue(new ApiError({ status, code, message: 'x', requestId: 'req_1' }));
    renderBlock();
    ask();
    expect(await screen.findByText(title)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Повторить' })).toBeNull();
    // The form stays usable for another question.
    fireEvent.change(input(), { target: { value: 'Ещё вопрос' } });
    expect(askButton()).toBeEnabled();
  });

  it('retries polling an accepted question after a network error without asking again', async () => {
    const post = vi.spyOn(api, 'askQuestion').mockResolvedValue(queued());
    vi.spyOn(api, 'getQuestion').mockRejectedValueOnce(new NetworkError()).mockResolvedValueOnce(answered());
    renderBlock();
    ask();
    fireEvent.click(await screen.findByRole('button', { name: 'Повторить' }));
    expect(await screen.findByText('Ответ AI по данным анализа')).toBeInTheDocument();
    expect(post).toHaveBeenCalledTimes(1);
  });
});
