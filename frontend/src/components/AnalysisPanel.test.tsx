import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import analysisCompleted from '../../../data/fixtures/contracts/v0.2/analysis-completed.json';
import analysisQueued from '../../../data/fixtures/contracts/v0.2/analysis-queued.json';
import bankEvidence from '../../../data/fixtures/contracts/v0.2/bank-evidence-unreviewed.json';
import companyFull from '../../../data/fixtures/contracts/v0.2/company-full.json';
import newsFixture from '../../../data/fixtures/contracts/v0.2/news.json';
import traceResponse from '../../../data/fixtures/contracts/v0.2/trace-response.json';
import insightBank from '../../../data/fixtures/contracts/v0.2/business-insight-bank-structural.json';
import taskError from '../../../data/fixtures/contracts/v0.2/task-error.json';
import { api } from '../api';
import { ApiError, NetworkError } from '../api/errors';
import { rememberAnalysisId, recallAnalysisId } from '../analysisMemory';
import { setDemoActorId } from '../demoActor';
import type {
  AgentTrace,
  AnalysisExecutionMode,
  AnalysisState,
  AnalysisStatus,
  BankEvidence,
  BusinessInsight,
  CompanyProfile,
  LlmMode,
  NewsItem,
  TraceResponse,
} from '../api/types';
import type { ApiMode } from '../config';
import { AnalysisPanel } from './AnalysisPanel';
import { SourceDrawerProvider } from './SourceDrawer';

const NEWS_URL = 'https://example.org/synthetic-contract-news';

const queued = () => structuredClone(analysisQueued) as AnalysisStatus;
const withState = (status: AnalysisState): AnalysisStatus => ({ ...queued(), status });
const completed = (patch: Partial<BusinessInsight> = {}, llmMode: LlmMode = 'mock'): AnalysisStatus => {
  const base = structuredClone(analysisCompleted) as AnalysisStatus;
  return { ...base, llm_mode: llmMode, insight: { ...base.insight!, llm_mode: llmMode, ...patch } };
};
const notFound = () => new ApiError({ status: 404, code: 'http_404', message: 'Ресурс не найден' });
/** Synthetic ErrorResponse as BE-06A sends it (backend/app/api/errors.py). */
const apiError = (status: number, code: string, message = 'Синтетическое сообщение сервера') =>
  new ApiError({ status, code, message, requestId: 'req_demo_001' });
const failedWith = (code: string, message = 'Синтетическая причина'): AnalysisStatus => ({
  ...withState('failed'),
  error: { code, message },
});

function renderPanel(mode: ApiMode = 'live') {
  return render(
    <SourceDrawerProvider company={companyFull as CompanyProfile} news={[newsFixture as NewsItem]}>
      <AnalysisPanel companyId="U_DEMO_001" newsId="news_demo_001" mode={mode} pollIntervalMs={5} />
    </SourceDrawerProvider>,
  );
}

const startButton = () => screen.getByRole('button', { name: 'Запустить анализ' });

beforeEach(() => {
  // No backend in unit tests: by default the mode is unknown, as when /capabilities is unreachable.
  vi.spyOn(api, 'getCapabilities').mockRejectedValue(new NetworkError());
});

afterEach(() => {
  vi.restoreAllMocks();
  window.sessionStorage.clear();
  setDemoActorId(null);
});

describe('analysis panel', () => {
  it('starts an analysis, polls through the steps and renders facts and hypotheses', async () => {
    const create = vi.spyOn(api, 'createAnalysis').mockResolvedValue(queued());
    const get = vi
      .spyOn(api, 'getAnalysis')
      .mockResolvedValueOnce(withState('planning'))
      .mockResolvedValueOnce(withState('verifying'))
      .mockResolvedValueOnce(completed());
    renderPanel();

    fireEvent.click(startButton());
    expect(await screen.findByRole('status')).toBeInTheDocument();
    expect(await screen.findByText('Суть события')).toBeInTheDocument();

    expect(create).toHaveBeenCalledWith(
      { company_id: 'U_DEMO_001', news_id: 'news_demo_001', scope: 'company' },
      expect.any(AbortSignal),
    );
    expect(get).toHaveBeenCalledTimes(3);
    expect(get).toHaveBeenCalledWith('analysis_demo_001', expect.any(AbortSignal));

    // event_summary is supported, why_relevant/risk/action are hypotheses.
    expect(screen.getAllByText('Факт')).toHaveLength(1);
    expect(screen.getAllByText('Гипотеза AI')).toHaveLength(3);
    expect(screen.getByText('Возможности не выявлены.')).toBeInTheDocument();
    expect(screen.getAllByText('Неопределённость: Условия договоров неизвестны').length).toBeGreaterThan(0);

    // Source chips open the sources panel; the article chip leads to its first-party link.
    expect(screen.getAllByRole('button', { name: 'Профиль компании: Кредитный продукт' }).length).toBeGreaterThan(0);
    fireEvent.click(screen.getAllByRole('button', { name: 'Новость' })[0]!);
    const drawer = screen.getByRole('dialog', { name: 'Новость' });
    expect(within(drawer).getByRole('link', { name: /первоисточник/ })).toHaveAttribute('href', NEWS_URL);
    fireEvent.keyDown(drawer, { key: 'Escape' });
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();

    expect(screen.getByText('Только синтетические данные; LLM не запускалась')).toBeInTheDocument();

    const text = document.body.textContent ?? '';
    for (const raw of ['CL_PRODUCT_LOA_MARK', 'news:news_demo_001', 'ai_hypothesis', 'supported', '%']) {
      expect(text).not.toContain(raw);
    }
  });

  describe('FE-QA-TEXTS: mode before the run from /capabilities', () => {
    const MOCK = 'Демонстрационный режим MOCK. Настоящая AI-модель не вызывается.';
    const DISABLED = 'AI-анализ сейчас отключён.';
    const NEUTRAL = 'Режим работы (Live AI или демонстрационный) будет указан в результате анализа.';
    const capabilities = (mode: AnalysisExecutionMode) =>
      vi.spyOn(api, 'getCapabilities').mockResolvedValue({ analysis_execution_mode: mode });

    it('mock: demo banner before the run, the button stays', async () => {
      capabilities('mock');
      renderPanel();
      expect(await screen.findByText(MOCK)).toBeInTheDocument();
      expect(screen.queryByText(NEUTRAL)).not.toBeInTheDocument();
      expect(startButton()).toBeEnabled();
    });

    it('disabled: says analysis is off and offers no start button', async () => {
      const create = vi.spyOn(api, 'createAnalysis');
      capabilities('disabled');
      renderPanel();
      expect(await screen.findByText(DISABLED)).toBeInTheDocument();
      expect(screen.queryByRole('button', { name: 'Запустить анализ' })).not.toBeInTheDocument();
      expect(screen.queryByText(MOCK)).not.toBeInTheDocument();
      expect(create).not.toHaveBeenCalled();
    });

    it('live: the plain button, no demo banner and no promise of an AI answer', async () => {
      const get = capabilities('live');
      renderPanel();
      await act(async () => {});
      expect(get).toHaveBeenCalledTimes(1);
      expect(startButton()).toBeEnabled();
      expect(screen.queryByText(MOCK)).not.toBeInTheDocument();
      expect(screen.queryByText(NEUTRAL)).not.toBeInTheDocument();
      expect(screen.queryByText(/AI разберёт/)).not.toBeInTheDocument();
    });

    it.each([
      ['network', () => new NetworkError()],
      ['401', () => apiError(401, 'http_401')],
      ['404', () => notFound()],
    ])('endpoint error (%s): neutral text, no guessed LIVE or MOCK', async (_name, error) => {
      vi.spyOn(api, 'getCapabilities').mockRejectedValue(error());
      renderPanel();
      expect(await screen.findByText(NEUTRAL)).toBeInTheDocument();
      expect(screen.queryByText(MOCK)).not.toBeInTheDocument();
      expect(screen.queryByText(/^LIVE$/)).not.toBeInTheDocument();
      expect(startButton()).toBeEnabled();
    });

    it('while loading: neutral text, the mode is not guessed', () => {
      vi.spyOn(api, 'getCapabilities').mockReturnValue(new Promise(() => {}));
      renderPanel();
      expect(screen.getByText(NEUTRAL)).toBeInTheDocument();
      expect(screen.queryByText(MOCK)).not.toBeInTheDocument();
    });

    it('after the run the result llm_mode wins over capabilities', async () => {
      capabilities('mock');
      vi.spyOn(api, 'createAnalysis').mockResolvedValue(queued());
      vi.spyOn(api, 'getAnalysis').mockResolvedValue(completed({}, 'live'));
      renderPanel();
      expect(await screen.findByText(MOCK)).toBeInTheDocument();
      fireEvent.click(startButton());
      expect(await screen.findByText('Ответ сгенерирован AI')).toBeInTheDocument();
      expect(screen.queryByText(MOCK)).not.toBeInTheDocument();
    });

    // Integration with AI-QUESTIONS (#52): the same single /capabilities answer closes the question form.
    const questionInput = () => screen.getByLabelText('Ваш вопрос');
    const runToResult = async () => {
      vi.spyOn(api, 'createAnalysis').mockResolvedValue(queued());
      vi.spyOn(api, 'getAnalysis').mockResolvedValue(completed());
      renderPanel();
      await act(async () => {});
      fireEvent.click(startButton());
      expect(await screen.findByText('Уточнить у AI')).toBeInTheDocument();
    };

    it.each(['mock', 'disabled'] as const)('%s: the question form is closed before asking', async (mode) => {
      const get = capabilities(mode);
      const ask = vi.spyOn(api, 'askQuestion');
      if (mode === 'disabled') {
        // No start button in disabled mode: the result comes from an analysis accepted earlier.
        vi.spyOn(api, 'getAnalysis').mockResolvedValue(completed());
        setDemoActorId('demo_ceo');
        rememberAnalysisId('U_DEMO_001', 'news_demo_001', 'analysis_demo_001');
        renderPanel();
        expect(await screen.findByText('Уточнить у AI')).toBeInTheDocument();
      } else {
        await runToResult();
      }
      expect(screen.getByText('AI-ответы сейчас выключены')).toBeInTheDocument();
      expect(questionInput()).toBeDisabled();
      expect(screen.getByRole('button', { name: 'Спросить' })).toBeDisabled();
      expect(ask).not.toHaveBeenCalled();
      expect(get).toHaveBeenCalledTimes(1);
    });

    it('live: the question form stays open', async () => {
      capabilities('live');
      await runToResult();
      expect(screen.queryByText('AI-ответы сейчас выключены')).not.toBeInTheDocument();
      expect(questionInput()).toBeEnabled();
    });

    it('capabilities error: the question form stays open and the mode is not guessed', async () => {
      await runToResult(); // beforeEach: /capabilities fails with a network error.
      expect(screen.queryByText('AI-ответы сейчас выключены')).not.toBeInTheDocument();
      expect(questionInput()).toBeEnabled();
    });
  });

  it('labels a mock answer as not real AI', async () => {
    vi.spyOn(api, 'createAnalysis').mockResolvedValue(queued());
    vi.spyOn(api, 'getAnalysis').mockResolvedValue(completed());
    renderPanel();
    fireEvent.click(startButton());

    expect(await screen.findByText('Демонстрационный ответ (mock), не настоящий AI.')).toBeInTheDocument();
    expect(screen.queryByText('Ответ сгенерирован AI')).not.toBeInTheDocument();
  });

  it.each(['mock', 'live'] as const)('shows the investment disclaimer with a %s result', async (mode) => {
    vi.spyOn(api, 'createAnalysis').mockResolvedValue(queued());
    vi.spyOn(api, 'getAnalysis').mockResolvedValue(completed({}, mode));
    renderPanel();
    fireEvent.click(startButton());
    expect(await screen.findByText('Не является инвестиционной рекомендацией.')).toBeInTheDocument();
  });

  it('labels replay and treats a mock status as mock even if the insight says live', async () => {
    vi.spyOn(api, 'createAnalysis').mockResolvedValue(queued());
    vi.spyOn(api, 'getAnalysis').mockResolvedValue({ ...completed({}, 'live'), llm_mode: 'mock' });
    renderPanel();
    fireEvent.click(startButton());
    expect(await screen.findByText('Демонстрационный ответ (mock), не настоящий AI.')).toBeInTheDocument();
  });

  it('shows the live label only for a live answer', async () => {
    vi.spyOn(api, 'createAnalysis').mockResolvedValue(queued());
    vi.spyOn(api, 'getAnalysis').mockResolvedValue(completed({}, 'replay'));
    const { unmount } = renderPanel();
    fireEvent.click(startButton());
    expect(await screen.findByText('Записанный ответ (replay), не новая генерация AI.')).toBeInTheDocument();
    unmount();

    vi.spyOn(api, 'getAnalysis').mockResolvedValue(completed({}, 'live'));
    renderPanel();
    fireEvent.click(startButton());
    expect(await screen.findByText('Ответ сгенерирован AI')).toBeInTheDocument();
    expect(screen.queryByText(/mock/)).not.toBeInTheDocument();
  });

  it('shows a not found bank position as a separate card', async () => {
    vi.spyOn(api, 'createAnalysis').mockResolvedValue(queued());
    vi.spyOn(api, 'getAnalysis').mockResolvedValue(completed());
    const evidence = vi.spyOn(api, 'getBankEvidence');
    renderPanel();
    fireEvent.click(startButton());

    const card = (await screen.findByRole('heading', { name: 'Позиция Альфа-Банка' })).closest('section')!;
    expect(within(card).getByText('Подтверждённая позиция банка по этому событию не найдена.')).toBeInTheDocument();
    expect(within(card).getByText('В демонстрационном режиме поиск по банковским материалам не выполнялся.')).toBeInTheDocument();
    expect(card.textContent).not.toMatch(/Банк не нашёл/);
    expect(evidence).not.toHaveBeenCalled();
  });

  const supportedInsight = () => structuredClone(insightBank) as BusinessInsight;
  const evidence = (patch: Partial<BankEvidence> = {}): BankEvidence => ({ ...(bankEvidence as BankEvidence), ...patch });

  async function bankCard(evidenceMock: () => void) {
    vi.spyOn(api, 'createAnalysis').mockResolvedValue(queued());
    vi.spyOn(api, 'getAnalysis').mockResolvedValue(completed(supportedInsight()));
    evidenceMock();
    renderPanel();
    fireEvent.click(startButton());
    return (await screen.findByRole('heading', { name: 'Позиция Альфа-Банка' })).closest('section')!;
  }

  const SUMMARY = 'Синтетический пример формы; reviewed и содержание не проверены этим DTO';

  it('shows a supported position with reviewed evidence, document, page and date', async () => {
    const get = vi.fn().mockResolvedValue(evidence({ review_status: 'reviewed', document_date: '2026-03-15', page_number: 4 }));
    const card = await bankCard(() => vi.spyOn(api, 'getBankEvidence').mockImplementation(get));

    expect(await within(card).findByText(/Цитата из материала Альфа-Банка \(дата документа: 15 марта 2026/)).toBeInTheDocument();
    expect(within(card).getByText(SUMMARY)).toBeInTheDocument();
    expect(within(card).getByText('Синтетический документ, не материал банка')).toBeInTheDocument();
    expect(within(card).getByText(/стр\. 4 · 15 марта 2026/)).toBeInTheDocument();
    expect(within(card).queryByText('Историческая аналитика')).not.toBeInTheDocument();
    expect(within(card).queryByText(/Недостаточно подтверждения/)).not.toBeInTheDocument();
    expect(get).toHaveBeenCalledWith('evidence_demo_001', expect.any(AbortSignal));
  });

  it('labels an old reviewed document as historical analytics', async () => {
    const card = await bankCard(() =>
      vi.spyOn(api, 'getBankEvidence').mockResolvedValue(evidence({ review_status: 'reviewed', document_date: '2021-06-01' })),
    );
    expect(await within(card).findByText('Историческая аналитика')).toBeInTheDocument();
    expect(within(card).getByText(/историческое суждение, а не текущая позиция банка/)).toBeInTheDocument();
    expect(within(card).getByText(/дата документа: 1 июня 2021/)).toBeInTheDocument();
  });

  it('says the date is unknown for reviewed evidence without a date', async () => {
    const card = await bankCard(() =>
      vi.spyOn(api, 'getBankEvidence').mockResolvedValue(evidence({ review_status: 'reviewed', document_date: null })),
    );
    expect(await within(card).findByText(/дата документа: дата неизвестна/)).toBeInTheDocument();
    expect(within(card).getByText(/актуальность позиции не подтверждена/)).toBeInTheDocument();
  });

  it.each([
    ['unreviewed', 'фрагмент ещё не проверен'],
    ['rejected', 'фрагмент отклонён при проверке'],
  ] as const)('does not confirm the position with %s evidence', async (status, note) => {
    const card = await bankCard(() =>
      vi.spyOn(api, 'getBankEvidence').mockResolvedValue(evidence({ review_status: status })),
    );
    expect(await within(card).findByText('Недостаточно подтверждения.')).toBeInTheDocument();
    expect(within(card).getByText(new RegExp(note))).toBeInTheDocument();
    expect(within(card).getByText(/стр\. 1 · дата неизвестна/)).toBeInTheDocument();
    expect(within(card).queryByText(/Цитата из материала Альфа-Банка/)).not.toBeInTheDocument();
    expect(within(card).queryByText(SUMMARY)).not.toBeInTheDocument();
  });

  it.each([
    [404, 'не найдено'],
    [503, 'сервис временно недоступен'],
  ])('does not confirm the position when evidence fails with %i', async (status, title) => {
    const card = await bankCard(() =>
      vi
        .spyOn(api, 'getBankEvidence')
        .mockRejectedValue(new ApiError({ status, code: `http_${status}`, message: 'x' })),
    );
    expect(await within(card).findByText('Недостаточно подтверждения.')).toBeInTheDocument();
    expect(within(card).getByText(`Не удалось загрузить источник: ${title}`)).toBeInTheDocument();
    expect(within(card).queryByText(/Цитата из материала Альфа-Банка/)).not.toBeInTheDocument();
    expect(within(card).queryByText(SUMMARY)).not.toBeInTheDocument();
  });

  it('does not confirm the position when the server returns another evidence_id', async () => {
    const card = await bankCard(() =>
      vi
        .spyOn(api, 'getBankEvidence')
        .mockResolvedValue(evidence({ evidence_id: 'evidence_other', review_status: 'reviewed', document_date: '2026-03-15' })),
    );
    expect(await within(card).findByText('Недостаточно подтверждения.')).toBeInTheDocument();
    expect(within(card).getByText('Сервер вернул другой источник вместо запрошенного')).toBeInTheDocument();
    expect(within(card).queryByText(/Цитата из материала Альфа-Банка/)).not.toBeInTheDocument();
    expect(within(card).queryByText(SUMMARY)).not.toBeInTheDocument();
  });

  it('confirms nothing while one of several evidence fragments is unreviewed', async () => {
    const insight = supportedInsight();
    insight.bank_position.evidence_ids = ['evidence_demo_001', 'evidence_demo_002'];
    vi.spyOn(api, 'createAnalysis').mockResolvedValue(queued());
    vi.spyOn(api, 'getAnalysis').mockResolvedValue(completed(insight));
    vi.spyOn(api, 'getBankEvidence').mockImplementation(async (id) =>
      evidence({ evidence_id: id, review_status: id === 'evidence_demo_001' ? 'reviewed' : 'unreviewed' }),
    );
    renderPanel();
    fireEvent.click(startButton());
    expect(await screen.findByText('Недостаточно подтверждения.')).toBeInTheDocument();
    expect(screen.queryByText(/Цитата из материала Альфа-Банка/)).not.toBeInTheDocument();
  });

  it('shows the failure message and runs again', async () => {
    const create = vi.spyOn(api, 'createAnalysis').mockResolvedValue(queued());
    vi.spyOn(api, 'getAnalysis').mockResolvedValueOnce({ ...withState('failed'), error: taskError }).mockResolvedValueOnce(completed());
    renderPanel();
    fireEvent.click(startButton());

    expect(await screen.findByText('Анализ завершился ошибкой')).toBeInTheDocument();
    expect(screen.getByText('Синтетический пример исчерпанной квоты')).toBeInTheDocument();
    expect(screen.queryByText('Суть события')).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Запустить новый анализ' }));
    expect(await screen.findByText('Суть события')).toBeInTheDocument();
    expect(create).toHaveBeenCalledTimes(2);
  });

  it('resumes polling the accepted analysis on retry instead of creating a new one', async () => {
    const create = vi.spyOn(api, 'createAnalysis').mockResolvedValue(queued());
    const get = vi
      .spyOn(api, 'getAnalysis')
      .mockRejectedValueOnce(new ApiError({ status: 503, code: 'http_503', message: 'Сервис временно недоступен' }))
      .mockResolvedValueOnce(completed());
    renderPanel();
    fireEvent.click(startButton());

    expect(await screen.findByText(/Повтор продолжит проверку уже запущенного анализа/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Повторить' }));
    expect(await screen.findByText('Суть события')).toBeInTheDocument();
    expect(create).toHaveBeenCalledTimes(1);
    expect(get).toHaveBeenLastCalledWith('analysis_demo_001', expect.any(AbortSignal));
  });

  it('FE-03 + FE-04: resumed polling, reviewed bank position, sources panel and trace work together', async () => {
    const create = vi.spyOn(api, 'createAnalysis').mockResolvedValue(queued());
    vi.spyOn(api, 'getAnalysis')
      .mockRejectedValueOnce(new ApiError({ status: 503, code: 'http_503', message: 'Сервис временно недоступен' }))
      .mockResolvedValueOnce(withState('verifying'))
      .mockResolvedValueOnce(completed(supportedInsight()));
    const getEvidence = vi
      .spyOn(api, 'getBankEvidence')
      .mockResolvedValue(evidence({ review_status: 'reviewed', document_date: '2026-03-15' }));
    vi.spyOn(api, 'getAnalysisTrace').mockResolvedValue(structuredClone(traceResponse) as TraceResponse);
    renderPanel();

    fireEvent.click(startButton());
    fireEvent.click(await screen.findByRole('button', { name: 'Повторить' }));
    const card = (await screen.findByRole('heading', { name: 'Позиция Альфа-Банка' })).closest('section')!;
    expect(await within(card).findByText(/Цитата из материала Альфа-Банка/)).toBeInTheDocument();
    expect(create).toHaveBeenCalledTimes(1);

    // The bank chip opens the same reviewed fragment in the sources panel, quoted.
    fireEvent.click(screen.getAllByRole('button', { name: 'Материал банка' })[0]!);
    const drawer = screen.getByRole('dialog', { name: 'Материал Альфа-Банка' });
    expect(await within(drawer).findByText('Синтетический документ, не материал банка')).toBeInTheDocument();
    expect(within(drawer).getByText(/Текст фрагмента/)).toBeInTheDocument();
    expect(getEvidence).toHaveBeenCalledWith('evidence_demo_001', expect.any(AbortSignal));
    fireEvent.keyDown(drawer, { key: 'Escape' });
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();

    fireEvent.click(screen.getByText('Как получен вывод'));
    expect(await screen.findByText('Синтетическая форма trace; реальный агент не выполнялся')).toBeInTheDocument();
    expect(within(card).getByText(/Цитата из материала Альфа-Банка/)).toBeInTheDocument();
  });

  it('starts a new analysis on retry when the accepted one is gone (404 while polling)', async () => {
    const create = vi.spyOn(api, 'createAnalysis').mockResolvedValue(queued());
    vi.spyOn(api, 'getAnalysis').mockRejectedValueOnce(notFound()).mockResolvedValueOnce(completed());
    renderPanel('live');
    fireEvent.click(startButton());

    expect(await screen.findByText('Анализ не найден')).toBeInTheDocument();
    expect(screen.queryByText(/Повтор продолжит проверку/)).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Повторить' }));
    expect(await screen.findByText('Суть события')).toBeInTheDocument();
    expect(create).toHaveBeenCalledTimes(2);
  });

  it('shows server errors with a retry', async () => {
    vi.spyOn(api, 'createAnalysis').mockRejectedValue(
      new ApiError({ status: 503, code: 'http_503', message: 'Сервис временно недоступен' }),
    );
    renderPanel();
    fireEvent.click(startButton());
    expect(await screen.findByText('Сервис временно недоступен')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Повторить' })).toBeInTheDocument();
  });

  it('rejects an insight for another article', async () => {
    vi.spyOn(api, 'createAnalysis').mockResolvedValue(queued());
    vi.spyOn(api, 'getAnalysis').mockResolvedValue(completed({ news_id: 'news_other' }));
    renderPanel();
    fireEvent.click(startButton());
    expect(await screen.findByText('Анализ завершился ошибкой')).toBeInTheDocument();
    expect(screen.queryByText('Суть события')).not.toBeInTheDocument();
  });

  it('stops polling after leaving the page', async () => {
    vi.spyOn(api, 'createAnalysis').mockResolvedValue(queued());
    const get = vi.spyOn(api, 'getAnalysis').mockResolvedValue(withState('running'));
    const { unmount } = renderPanel();
    fireEvent.click(startButton());

    await vi.waitFor(() => expect(get).toHaveBeenCalled());
    unmount();
    const calls = get.mock.calls.length;
    await act(() => new Promise((resolve) => setTimeout(resolve, 50)));
    expect(get.mock.calls.length).toBe(calls);
    expect((get.mock.calls.at(-1)![1] as AbortSignal).aborted).toBe(true);
  });

  describe('trace', () => {
    const openTrace = async () => {
      vi.spyOn(api, 'createAnalysis').mockResolvedValue(queued());
      vi.spyOn(api, 'getAnalysis').mockResolvedValue(completed());
      renderPanel();
      fireEvent.click(startButton());
      const summary = await screen.findByText('Как получен вывод');
      fireEvent.click(summary);
      return summary.closest('details')!;
    };
    const step = (patch: Partial<AgentTrace>): AgentTrace => ({
      ...(structuredClone(traceResponse) as TraceResponse).items[0]!,
      ...patch,
    });

    it('loads only after a completed analysis is opened and renders steps by step_index', async () => {
      const trace = vi.spyOn(api, 'getAnalysisTrace').mockResolvedValue({
        items: [
          step({
            trace_id: 't2',
            step_index: 2,
            phase: 'verification',
            summary: 'Третий шаг',
            source_refs: ['news:news_demo_001'],
          }),
          step({ trace_id: 't0', step_index: 0, summary: 'Первый шаг' }),
          step({
            trace_id: 't1',
            step_index: 1,
            phase: 'tool_call',
            tool_name: 'search_bank_evidence',
            status: 'failed',
            summary: 'Второй шаг',
            finished_at: null,
            error_code: 'tool_timeout',
          }),
        ],
      });
      const details = await openTrace();

      const items = await within(details).findAllByRole('listitem');
      expect(trace).toHaveBeenCalledWith('analysis_demo_001', expect.any(AbortSignal));
      expect(items.map((li) => li.querySelector('.trace__summary')?.textContent)).toEqual([
        'Первый шаг',
        'Второй шаг',
        'Третий шаг',
      ]);
      expect(within(items[0]!).getByText('Планирование')).toBeInTheDocument();
      expect(within(items[1]!).getByText('Вызов инструмента')).toBeInTheDocument();
      expect(within(items[1]!).getByText('search_bank_evidence')).toBeInTheDocument();
      expect(within(items[1]!).getByText('Ошибка')).toBeInTheDocument();
      expect(within(items[1]!).getByText(/не завершён · код ошибки: tool_timeout/)).toBeInTheDocument();
      expect(within(items[2]!).getByText('Проверка')).toBeInTheDocument();

      fireEvent.click(within(items[2]!).getByRole('button', { name: 'Новость' }));
      expect(screen.getByRole('dialog', { name: 'Новость' })).toBeInTheDocument();
    });

    it('renders the shared trace fixture as is', async () => {
      vi.spyOn(api, 'getAnalysisTrace').mockResolvedValue(structuredClone(traceResponse) as TraceResponse);
      const details = await openTrace();
      expect(
        await within(details).findByText('Синтетическая форма trace; реальный агент не выполнялся'),
      ).toBeInTheDocument();
      expect(within(details).getAllByRole('listitem')).toHaveLength(1);
    });

    it('says the trace is unavailable on error and keeps the insight', async () => {
      vi.spyOn(api, 'getAnalysisTrace').mockRejectedValue(notFound());
      const details = await openTrace();
      expect(await within(details).findByText('Ход анализа недоступен')).toBeInTheDocument();
      expect(screen.getByText('Суть события')).toBeInTheDocument();
      expect(screen.getByRole('heading', { name: 'Позиция Альфа-Банка' })).toBeInTheDocument();
      expect(screen.queryByText('Анализ завершился ошибкой')).not.toBeInTheDocument();
    });
  });

  describe('FE-05: BE-06A /analyses behaviour', () => {
    const noInsight = () => {
      expect(screen.queryByText('Суть события')).not.toBeInTheDocument();
      expect(screen.queryByText('Факт')).not.toBeInTheDocument();
    };

    it.each([
      [503, 'analysis_execution_disabled', 'Анализ на сервере выключен', /включить демо-исполнение анализа/, false],
      [503, 'analysis_queue_full', 'Очередь анализа заполнена', /Повторите через минуту/, true],
      [409, 'group_analysis_not_enabled', 'Групповой анализ пока недоступен', /только по одной компании/, true],
      [403, 'company_access_denied', 'Нет доступа', /нет доступа к этой компании/, true],
      [503, 'some_new_503', 'Сервис временно недоступен', /Синтетическое сообщение сервера/, true],
    ])('explains %i %s in Russian without a result', async (status, code, title, hint, canRetry) => {
      const create = vi.spyOn(api, 'createAnalysis').mockRejectedValue(apiError(status, code));
      const get = vi.spyOn(api, 'getAnalysis');
      renderPanel();
      fireEvent.click(startButton());

      expect(await screen.findByText(title)).toBeInTheDocument();
      expect(screen.getByText(hint)).toBeInTheDocument();
      expect(screen.getByText('Код запроса для команды: req_demo_001')).toBeInTheDocument();
      expect(screen.queryByText(code)).not.toBeInTheDocument();
      // Execution disabled cannot be fixed by retrying: no retry button.
      expect(screen.queryAllByRole('button', { name: 'Повторить' })).toHaveLength(canRetry ? 1 : 0);
      noInsight();
      expect(create).toHaveBeenCalledTimes(1);
      expect(get).not.toHaveBeenCalled();
    });

    it('409 analysis_already_active: no duplicate, explains it and offers a check and a reload', async () => {
      const create = vi
        .spyOn(api, 'createAnalysis')
        .mockRejectedValueOnce(apiError(409, 'analysis_already_active'))
        .mockResolvedValueOnce(queued());
      const get = vi.spyOn(api, 'getAnalysis').mockResolvedValue(completed());
      const reload = vi.fn();
      vi.spyOn(window, 'location', 'get').mockReturnValue({ ...window.location, reload });
      renderPanel();
      fireEvent.click(startButton());

      expect(await screen.findByText('Анализ уже выполняется')).toBeInTheDocument();
      expect(screen.getByText(/Второй не создаём/)).toBeInTheDocument();
      expect(screen.getByText(/Сервер не сообщил номер идущего анализа/)).toBeInTheDocument();
      noInsight();
      // The ErrorResponse has no analysis_id: nothing is polled or invented.
      expect(get).not.toHaveBeenCalled();
      expect(create).toHaveBeenCalledTimes(1);

      fireEvent.click(screen.getByRole('button', { name: 'Обновить страницу' }));
      expect(reload).toHaveBeenCalledTimes(1);

      // Once the other analysis is over, checking again starts a new one.
      fireEvent.click(screen.getByRole('button', { name: 'Проверить снова' }));
      expect(await screen.findByText('Суть события')).toBeInTheDocument();
      expect(create).toHaveBeenCalledTimes(2);
    });

    it('404 on POST names the article or company, not a missing route', async () => {
      vi.spyOn(api, 'createAnalysis').mockRejectedValue(notFound());
      renderPanel();
      fireEvent.click(startButton());

      expect(await screen.findByText('Новость или компания не найдена')).toBeInTheDocument();
      expect(document.body.textContent).not.toMatch(/не подключ/);
      noInsight();
    });

    it('only 501 says the function is not connected', async () => {
      vi.spyOn(api, 'createAnalysis').mockRejectedValue(apiError(501, 'http_501', 'Не реализовано'));
      renderPanel();
      fireEvent.click(startButton());

      expect(await screen.findByText('Функция на сервере не подключена')).toBeInTheDocument();
      noInsight();
    });

    it('409 with an analysis this tab started resumes polling it instead of a new one', async () => {
      setDemoActorId('demo_ceo');
      rememberAnalysisId('U_DEMO_001', 'news_demo_001', 'analysis_demo_001');
      // The remembered one is shown as failed on open; when 409 comes it has been restarted and is active.
      const get = vi
        .spyOn(api, 'getAnalysis')
        .mockResolvedValueOnce(withState('failed'))
        .mockResolvedValueOnce(withState('running'))
        .mockResolvedValueOnce(completed());
      const create = vi.spyOn(api, 'createAnalysis').mockRejectedValue(apiError(409, 'analysis_already_active'));
      renderPanel();

      fireEvent.click(await screen.findByRole('button', { name: 'Запустить новый анализ' }));
      expect(await screen.findByText('Суть события')).toBeInTheDocument();
      expect(create).toHaveBeenCalledTimes(1);
      expect(get).toHaveBeenLastCalledWith('analysis_demo_001', expect.any(AbortSignal));
      expect(screen.queryByText('Анализ уже выполняется')).not.toBeInTheDocument();
    });

    it('409 after a finished remembered analysis shows the conflict, not the old analysis', async () => {
      setDemoActorId('demo_ceo');
      // Analysis A of this tab failed; analysis B of the same news was started in another tab.
      rememberAnalysisId('U_DEMO_001', 'news_demo_001', 'analysis_A');
      const failedA = { ...failedWith('interrupted_by_restart'), analysis_id: 'analysis_A' };
      const get = vi.spyOn(api, 'getAnalysis').mockResolvedValue(failedA);
      const create = vi.spyOn(api, 'createAnalysis').mockRejectedValue(apiError(409, 'analysis_already_active'));
      renderPanel();

      fireEvent.click(await screen.findByRole('button', { name: 'Запустить новый анализ' }));
      expect(await screen.findByText('Анализ уже выполняется')).toBeInTheDocument();
      expect(screen.queryByText('Анализ завершился ошибкой')).not.toBeInTheDocument();
      expect(screen.queryByText(/Сервер перезапустился/)).not.toBeInTheDocument();
      expect(create).toHaveBeenCalledTimes(1);
      // One GET on open, one to check whether A is still active; no polling of A afterwards.
      expect(get).toHaveBeenCalledTimes(2);
      await act(() => new Promise((resolve) => setTimeout(resolve, 50)));
      expect(get).toHaveBeenCalledTimes(2);
    });

    it('409 after a completed remembered analysis does not show the old result', async () => {
      setDemoActorId('demo_ceo');
      rememberAnalysisId('U_DEMO_001', 'news_demo_001', 'analysis_A');
      vi.spyOn(api, 'getAnalysis').mockResolvedValue(withState('failed'));
      renderPanel();
      await screen.findByRole('button', { name: 'Запустить новый анализ' });
      vi.spyOn(api, 'getAnalysis').mockResolvedValue(completed());
      vi.spyOn(api, 'createAnalysis').mockRejectedValue(apiError(409, 'analysis_already_active'));

      fireEvent.click(screen.getByRole('button', { name: 'Запустить новый анализ' }));
      expect(await screen.findByText('Анализ уже выполняется')).toBeInTheDocument();
      expect(screen.queryByText('Суть события')).not.toBeInTheDocument();
    });

    it('failed interrupted_by_restart: shows the reason, the closed trace and starts a new analysis', async () => {
      const create = vi.spyOn(api, 'createAnalysis').mockResolvedValue(queued());
      vi.spyOn(api, 'getAnalysis')
        .mockResolvedValueOnce(withState('running'))
        .mockResolvedValueOnce(failedWith('interrupted_by_restart', 'Задание прервано перезапуском сервера'))
        .mockResolvedValueOnce(completed());
      const trace = vi.spyOn(api, 'getAnalysisTrace').mockResolvedValue({
        items: [
          {
            ...(structuredClone(traceResponse) as TraceResponse).items[0]!,
            step_index: 0,
            phase: 'tool_call',
            tool_name: 'build_insight_mock',
            status: 'failed',
            summary: 'Синтетический прерванный шаг',
            error_code: 'interrupted_by_restart',
          },
        ],
      });
      renderPanel();
      fireEvent.click(startButton());

      expect(await screen.findByText('Анализ завершился ошибкой')).toBeInTheDocument();
      expect(screen.getByText('Сервер перезапустился во время анализа, результат не сохранён.')).toBeInTheDocument();
      noInsight();

      fireEvent.click(screen.getByText('Как получен вывод'));
      expect(await screen.findByText('Синтетический прерванный шаг')).toBeInTheDocument();
      expect(screen.getByText('build_insight_mock')).toBeInTheDocument();
      expect(trace).toHaveBeenCalledWith('analysis_demo_001', expect.any(AbortSignal));

      fireEvent.click(screen.getByRole('button', { name: 'Запустить новый анализ' }));
      expect(await screen.findByText('Суть события')).toBeInTheDocument();
      expect(create).toHaveBeenCalledTimes(2);
    });

    it.each([
      ['news_empty', 'В новости недостаточно текста для анализа.'],
      ['insufficient_context', 'Недостаточно подтверждённых сведений о компании для анализа.'],
      ['analysis_execution_failed', 'Сервер не смог выполнить или проверить анализ.'],
      ['llm_error', 'Модель AI не ответила или не настроена на сервере, результат не сформирован.'],
      ['llm_unusable_answer', 'Модель AI вернула непригодный ответ, результат не сформирован.'],
      ['some_future_code', 'Синтетическая причина'],
    ])('failed %s: shows the reason and a new run button', async (code, reason) => {
      vi.spyOn(api, 'createAnalysis').mockResolvedValue(queued());
      vi.spyOn(api, 'getAnalysis').mockResolvedValue(failedWith(code));
      renderPanel();
      fireEvent.click(startButton());

      expect(await screen.findByText(reason)).toBeInTheDocument();
      expect(screen.queryByText(code)).not.toBeInTheDocument();
      expect(screen.getByRole('button', { name: 'Запустить новый анализ' })).toBeInTheDocument();
      noInsight();
    });

    it('progress follows queued → running → verifying without a planning step that never comes', async () => {
      vi.spyOn(api, 'createAnalysis').mockResolvedValue(queued());
      let resolveVerifying: (value: AnalysisStatus) => void = () => {};
      let resolveCompleted: (value: AnalysisStatus) => void = () => {};
      const get = vi
        .spyOn(api, 'getAnalysis')
        .mockResolvedValueOnce(withState('running'))
        .mockImplementationOnce(() => new Promise((resolve) => (resolveVerifying = resolve)))
        .mockImplementationOnce(() => new Promise((resolve) => (resolveCompleted = resolve)));
      renderPanel();
      fireEvent.click(startButton());

      const progress = await screen.findByText(/Анализ выполняется: выполняется/);
      const steps = progress.closest('[role="status"]')!.querySelectorAll('li');
      expect([...steps].map((li) => li.textContent)).toEqual(['В очереди', 'Выполняется', 'Проверка источников']);
      expect(steps[0]).toHaveClass('is-done');
      expect(steps[1]).toHaveClass('is-current');
      expect(screen.queryByText('Планирование')).not.toBeInTheDocument();

      await vi.waitFor(() => expect(get).toHaveBeenCalledTimes(2));
      await act(async () => resolveVerifying(withState('verifying')));
      expect(await screen.findByText(/Анализ выполняется: проверка источников/)).toBeInTheDocument();
      expect(screen.queryByText('Планирование')).not.toBeInTheDocument();
      await vi.waitFor(() => expect(get).toHaveBeenCalledTimes(3));
      await act(async () => resolveCompleted(completed()));
      expect(await screen.findByText('Суть события')).toBeInTheDocument();
    });

    it('still shows planning when a server does report it', async () => {
      vi.spyOn(api, 'createAnalysis').mockResolvedValue(queued());
      vi.spyOn(api, 'getAnalysis').mockResolvedValue(withState('planning'));
      renderPanel();
      fireEvent.click(startButton());
      const progress = await screen.findByText(/Анализ выполняется: планирование/);
      expect(within(progress.closest('[role="status"]') as HTMLElement).getByText('Планирование')).toHaveClass(
        'is-current',
      );
    });

    it('mock result: MOCK badge, contract «not found» wording, no invented scores', async () => {
      vi.spyOn(api, 'createAnalysis').mockResolvedValue(queued());
      vi.spyOn(api, 'getAnalysis').mockResolvedValue(completed());
      renderPanel();
      fireEvent.click(startButton());

      expect(await screen.findByText('MOCK')).toBeInTheDocument();
      const card = screen.getByRole('heading', { name: 'Позиция Альфа-Банка' }).closest('section')!;
      expect(within(card).getByText('Подтверждённая позиция банка по этому событию не найдена.')).toBeInTheDocument();
      expect(within(card).getByText(/поиск по банковским материалам не выполнялся/)).toBeInTheDocument();
      expect(card.textContent).not.toMatch(/\d+\s*%|балл|оценка:/i);
    });

    it('trace step still started is shown as running', async () => {
      vi.spyOn(api, 'createAnalysis').mockResolvedValue(queued());
      vi.spyOn(api, 'getAnalysis').mockResolvedValue(completed());
      vi.spyOn(api, 'getAnalysisTrace').mockResolvedValue({
        items: [
          {
            ...(structuredClone(traceResponse) as TraceResponse).items[0]!,
            step_index: 1,
            phase: 'verification',
            tool_name: 'verify_mock_insight',
            status: 'started',
            summary: 'Синтетическая проверка',
            finished_at: null,
          },
        ],
      });
      renderPanel();
      fireEvent.click(startButton());
      fireEvent.click(await screen.findByText('Как получен вывод'));

      const item = (await screen.findByText('Синтетическая проверка')).closest('li')!;
      expect(within(item).getByText('Выполняется')).toBeInTheDocument();
      expect(within(item).getByText(/ещё выполняется/)).toBeInTheDocument();
      expect(within(item).queryByText(/не завершён/)).not.toBeInTheDocument();
    });

    it('live mode: backend down is an error, never a silent switch to fixtures', async () => {
      const create = vi.spyOn(api, 'createAnalysis').mockRejectedValue(new NetworkError());
      renderPanel('live');
      expect(screen.queryByText(/В режиме фикстур/)).not.toBeInTheDocument();
      fireEvent.click(startButton());

      expect(await screen.findByText('Нет связи с сервером')).toBeInTheDocument();
      expect(screen.getByText('Не удалось подключиться к серверу. Попробуйте ещё раз позже.')).toBeInTheDocument();
      expect(screen.queryByText(/backend/)).not.toBeInTheDocument();
      noInsight();
      expect(screen.queryByText(/фикстур|синтетическ/i)).not.toBeInTheDocument();
      expect(create).toHaveBeenCalledTimes(1);
    });
  });

  describe('INT-01 FE-5/FE-6: reopening and first poll', () => {
    it('remembers the accepted analysis and shows it again after a reload', async () => {
      setDemoActorId('demo_ceo');
      const create = vi.spyOn(api, 'createAnalysis').mockResolvedValue(queued());
      const get = vi.spyOn(api, 'getAnalysis').mockResolvedValue(completed());
      const { unmount } = renderPanel();
      fireEvent.click(startButton());
      expect(await screen.findByText('Суть события')).toBeInTheDocument();
      expect(recallAnalysisId('U_DEMO_001', 'news_demo_001')).toBe('analysis_demo_001');
      unmount();

      renderPanel();
      expect(await screen.findByText('Суть события')).toBeInTheDocument();
      expect(create).toHaveBeenCalledTimes(1);
      expect(get).toHaveBeenLastCalledWith('analysis_demo_001', expect.any(AbortSignal));
    });

    it('keeps analyses of different roles apart', async () => {
      setDemoActorId('demo_ceo');
      rememberAnalysisId('U_DEMO_001', 'news_demo_001', 'analysis_demo_001');
      setDemoActorId('demo_cfo');
      const get = vi.spyOn(api, 'getAnalysis');
      renderPanel();
      expect(startButton()).toBeInTheDocument();
      expect(get).not.toHaveBeenCalled();
    });

    it('forgets a remembered analysis the server answers 404 for and offers a new run', async () => {
      setDemoActorId('demo_ceo');
      rememberAnalysisId('U_DEMO_001', 'news_demo_001', 'analysis_demo_001');
      const get = vi.spyOn(api, 'getAnalysis').mockRejectedValue(notFound());
      renderPanel();

      await vi.waitFor(() => expect(get).toHaveBeenCalledTimes(1));
      expect(await screen.findByRole('button', { name: 'Запустить анализ' })).toBeInTheDocument();
      expect(screen.queryByText('Анализ не найден')).not.toBeInTheDocument();
      expect(recallAnalysisId('U_DEMO_001', 'news_demo_001')).toBeNull();
    });

    it('works without storage', async () => {
      setDemoActorId('demo_ceo');
      vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => {
        throw new Error('blocked');
      });
      vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
        throw new Error('blocked');
      });
      vi.spyOn(api, 'createAnalysis').mockResolvedValue(queued());
      vi.spyOn(api, 'getAnalysis').mockResolvedValue(completed());
      renderPanel();
      fireEvent.click(startButton());
      expect(await screen.findByText('Суть события')).toBeInTheDocument();
    });

    it('checks the first time after 500 ms, then at the regular interval', async () => {
      vi.spyOn(api, 'createAnalysis').mockResolvedValue(queued());
      const get = vi.spyOn(api, 'getAnalysis').mockResolvedValue(withState('running'));
      render(
        <SourceDrawerProvider company={companyFull as CompanyProfile} news={[newsFixture as NewsItem]}>
          <AnalysisPanel companyId="U_DEMO_001" newsId="news_demo_001" mode="live" pollIntervalMs={60_000} />
        </SourceDrawerProvider>,
      );
      fireEvent.click(startButton());
      await vi.waitFor(() => expect(get).toHaveBeenCalledTimes(1), { timeout: 1500 });
      await act(() => new Promise((resolve) => setTimeout(resolve, 700)));
      expect(get).toHaveBeenCalledTimes(1);
    });
  });
});
