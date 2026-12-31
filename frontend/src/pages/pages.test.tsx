import { fireEvent, render, screen, within } from '@testing-library/react';
import { RouterProvider, createMemoryRouter } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';
import companyFull from '../../../data/fixtures/contracts/v0.2/company-full.json';
import rankedNews from '../../../data/fixtures/contracts/v0.2/ranked-news.json';
import { api } from '../api';
import { ApiError, NetworkError } from '../api/errors';
import type { CompanyProfile, NewsPage, RankedNews } from '../api/types';
import { setDemoActorId } from '../demoActor';

vi.mock('../config', () => ({
  config: { apiBaseUrl: '', mode: 'fixtures', demoActorId: null },
  readConfig: vi.fn(),
}));

const { routes } = await import('../routes');
const { NEWS_PAGE_SIZE } = await import('./NewsFeedPage');

const FEED = '/companies/U_DEMO_001';

function renderAt(path: string) {
  const router = createMemoryRouter(routes, { initialEntries: [path] });
  render(<RouterProvider router={router} />);
  return router;
}

function page(items: RankedNews[], total: number, offset = 0): NewsPage {
  return {
    items,
    total,
    limit: NEWS_PAGE_SIZE,
    offset,
    ranking_as_of: '2026-10-20T12:00:00+03:00',
    ranking_version: 'ranker_v1',
  };
}

const ranked = (id: string): RankedNews => {
  const base = structuredClone(rankedNews) as RankedNews;
  return { ...base, news: { ...base.news, news_id: id, title: `Новость ${id}` } };
};

afterEach(() => {
  vi.restoreAllMocks();
  window.sessionStorage.clear();
});

describe('news feed', () => {
  it('shows company header and cards with readable labels', async () => {
    setDemoActorId('demo_cfo');
    renderAt(FEED);

    expect(await screen.findByRole('heading', { name: 'Синтетическая компания 001' })).toBeInTheDocument();
    expect(screen.getByText('клиент банка')).toBeInTheDocument();
    expect(screen.getByText(/Лента для роли «Финансовый директор»/)).toBeInTheDocument();

    const cards = await screen.findAllByRole('article');
    expect(cards).toHaveLength(2);
    const [dated, undated] = cards as [HTMLElement, HTMLElement];

    expect(within(dated).getByText('Высокая значимость')).toBeInTheDocument();
    expect(within(dated).getByText('Процентные ставки')).toBeInTheDocument();
    expect(within(dated).getByText('Условия кредитования')).toBeInTheDocument();
    expect(within(dated).getByText(/^Synthetic fixture · 20 октября 2026/)).toBeInTheDocument();
    // summary is null → body_text excerpt
    expect(within(dated).getByText(/Вымышленный материал/)).toBeInTheDocument();
    expect(within(dated).getByText('Банковский продукт:')).toBeInTheDocument();
    expect(within(dated).getByText(/Итого 7 баллов — это порядок сортировки/)).toBeInTheDocument();
    expect(within(dated).getByRole('link', { name: /первоисточник/ })).toHaveAttribute(
      'href',
      'https://example.org/synthetic-contract-news',
    );

    expect(within(undated).getByText('Источник не указан · дата неизвестна')).toBeInTheDocument();
    expect(within(undated).getByText('Тема не определена')).toBeInTheDocument();
    expect(within(undated).getByText(/Совпадений с профилем компании не найдено/)).toBeInTheDocument();

    // No technical codes or probabilities on screen.
    const text = document.body.textContent ?? '';
    for (const code of ['interest_rates', 'credit_conditions', 'product_match', 'ranker_v1', '%']) {
      expect(text).not.toContain(code);
    }
  });

  it('passes ranking_as_of from the first page when loading more', async () => {
    setDemoActorId('demo_cfo');
    const listNews = vi
      .spyOn(api, 'listNews')
      .mockResolvedValueOnce(page([ranked('n1')], 2))
      .mockResolvedValueOnce(page([ranked('n2')], 2, 1));
    renderAt(FEED);

    expect(await screen.findByText('Новость n1')).toBeInTheDocument();
    expect(listNews.mock.calls[0]![0]).toEqual({ company_id: 'U_DEMO_001', limit: NEWS_PAGE_SIZE, offset: 0 });

    fireEvent.click(screen.getByRole('button', { name: 'Показать ещё' }));
    expect(await screen.findByText('Новость n2')).toBeInTheDocument();
    expect(listNews.mock.calls[1]![0]).toEqual({
      company_id: 'U_DEMO_001',
      limit: NEWS_PAGE_SIZE,
      offset: 1,
      ranking_as_of: '2026-10-20T12:00:00+03:00',
    });
    expect(screen.queryByRole('button', { name: 'Показать ещё' })).not.toBeInTheDocument();
    expect(screen.getByText(/Показано 2 из 2/)).toBeInTheDocument();
  });

  it('shows the empty state', async () => {
    setDemoActorId('demo_cfo');
    vi.spyOn(api, 'listNews').mockResolvedValue(page([], 0));
    renderAt(FEED);
    expect(await screen.findByText('Новостей для компании пока нет')).toBeInTheDocument();
  });

  it.each([
    [new ApiError({ status: 403, code: 'company_access_denied', message: 'x' }), 'Нет доступа'],
    [new ApiError({ status: 404, code: 'http_404', message: 'x' }), 'Не найдено'],
    [new ApiError({ status: 422, code: 'validation_error', message: 'x' }), 'Некорректный запрос'],
    [new ApiError({ status: 503, code: 'http_503', message: 'x' }), 'Сервис временно недоступен'],
    [new NetworkError(), 'Нет связи с сервером'],
  ])('shows a Russian error for %s', async (error, title) => {
    setDemoActorId('demo_cfo');
    vi.spyOn(api, 'listNews').mockRejectedValue(error);
    renderAt(FEED);
    const alert = await screen.findByRole('alert');
    expect(within(alert).getByText(title)).toBeInTheDocument();
    expect(within(alert).getByRole('button', { name: 'Повторить' })).toBeInTheDocument();
    // The company header stays visible when only the feed fails.
    expect(screen.getByRole('heading', { name: 'Синтетическая компания 001' })).toBeInTheDocument();
  });

  it('asks for a role on 401 and keeps the company after choosing it', async () => {
    setDemoActorId(null);
    const router = renderAt(FEED);
    fireEvent.click(await screen.findByRole('button', { name: /Генеральный директор/ }));
    expect(await screen.findByText(/Лента для роли «Генеральный директор»/)).toBeInTheDocument();
    expect(router.state.location.pathname).toBe(FEED);
  });

  it('switching the role in the header keeps the selected company', async () => {
    setDemoActorId('demo_cfo');
    const router = renderAt(FEED);
    expect(await screen.findByText(/Лента для роли «Финансовый директор»/)).toBeInTheDocument();
    fireEvent.change(screen.getByRole('combobox'), { target: { value: 'demo_ceo' } });
    expect(await screen.findByText(/Лента для роли «Генеральный директор»/)).toBeInTheDocument();
    expect(router.state.location.pathname).toBe(FEED);
  });

  it('labels profile facts per v0.2.1', async () => {
    setDemoActorId('demo_cfo');
    const company: CompanyProfile = {
      ...(structuredClone(companyFull) as CompanyProfile),
      client_type: 'CLOSE_CLIENT',
      is_large_business: true,
      revenue_amount: '16461799989.50',
      fts_flag: true,
      fts_country_name: 'Тестовая страна',
    };
    vi.spyOn(api, 'getCompany').mockResolvedValue(company);
    renderAt(FEED);
    expect(await screen.findByText('бывший клиент')).toBeInTheDocument();
    expect(screen.getByText('выручка компании >15 млрд ₽')).toBeInTheDocument();
    expect(screen.getByText('16 461 799 989,50 ₽')).toBeInTheDocument();
    expect(screen.getByText('Страна в данных ФТС')).toBeInTheDocument();
    expect(screen.getByText('Тестовая страна')).toBeInTheDocument();
    expect(document.body.textContent).not.toMatch(/крупный бизнес/i);
    expect(document.body.textContent).not.toContain('CLOSE_CLIENT');
  });

  it('INT-01 FE-4: no >15 bn badge when revenue is unknown', async () => {
    setDemoActorId('demo_cfo');
    vi.spyOn(api, 'getCompany').mockResolvedValue({
      ...(structuredClone(companyFull) as CompanyProfile),
      is_large_business: true,
      revenue_amount: null,
    });
    renderAt(FEED);
    expect(await screen.findByText('нет данных')).toBeInTheDocument();
    expect(screen.queryByText('выручка компании >15 млрд ₽')).not.toBeInTheDocument();
  });

  it('INT-01 FE-4: the companies list hides the badge without revenue', async () => {
    setDemoActorId('demo_cfo');
    const company = (patch: Partial<CompanyProfile>): CompanyProfile => ({
      ...(structuredClone(companyFull) as CompanyProfile),
      is_large_business: true,
      ...patch,
    });
    vi.spyOn(api, 'listCompanies').mockResolvedValue({
      items: [
        company({ company_id: 'U_DEMO_A', display_name: 'С выручкой', revenue_amount: '16000000000.00' }),
        company({ company_id: 'U_DEMO_B', display_name: 'Без выручки', revenue_amount: null }),
      ],
      total: 2,
      limit: 20,
      offset: 0,
    });
    renderAt('/domino');
    const list = within(await screen.findByRole('region', { name: 'Ваши компании' }));
    // The list shows only names; the profile line, revenue mark included, is the link's hint.
    expect(list.getByRole('link', { name: 'С выручкой' })).toHaveAttribute(
      'title',
      expect.stringContaining('выручка компании >15 млрд ₽'),
    );
    expect(list.getByRole('link', { name: 'Без выручки' }).getAttribute('title')).not.toContain('>15 млрд');
  });
});

describe('news detail', () => {
  it('opens from the feed with reasons and no analysis until it is started', async () => {
    setDemoActorId('demo_cfo');
    const getNews = vi.spyOn(api, 'getNews');
    renderAt(FEED);
    fireEvent.click(await screen.findByRole('link', { name: 'Синтетическая новость для контрактных тестов' }));

    expect(await screen.findByText('Текст публикации')).toBeInTheDocument();
    expect(screen.getByText(/Вымышленный материал о тестовом изменении/)).toBeInTheDocument();
    expect(screen.getByRole('link', { name: /первоисточник/ })).toHaveAttribute(
      'href',
      'https://example.org/synthetic-contract-news',
    );
    expect(screen.getByText('Банковский продукт:')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Запустить анализ' })).toBeInTheDocument();
    expect(screen.queryByText('Факт')).not.toBeInTheDocument();
    expect(screen.queryByText('Гипотеза AI')).not.toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'К ленте компании' })).toHaveAttribute('href', FEED);
    // GET /news/{id} does not exist in live yet: the article comes from the feed.
    expect(getNews).not.toHaveBeenCalled();
  });

  it('shows the article from the feed even if GET /news/{id} is missing', async () => {
    setDemoActorId('demo_cfo');
    const getNews = vi.spyOn(api, 'getNews').mockRejectedValue(new ApiError({ status: 404, code: 'http_404', message: 'x' }));
    renderAt(FEED);
    fireEvent.click(await screen.findByRole('link', { name: 'Синтетическая новость без даты публикации' }));
    expect(await screen.findByText('Текст публикации')).toBeInTheDocument();
    expect(screen.queryByText('Не найдено')).not.toBeInTheDocument();
    expect(getNews).not.toHaveBeenCalled();
  });

  it('runs a synthetic analysis end to end in fixtures mode', async () => {
    setDemoActorId('demo_cfo');
    renderAt(FEED);
    fireEvent.click(await screen.findByRole('link', { name: 'Синтетическая новость для контрактных тестов' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Запустить анализ' }));

    expect(await screen.findByText('Суть события', {}, { timeout: 5000 })).toBeInTheDocument();
    expect(screen.getByText('Демонстрационный ответ (mock), не настоящий AI.')).toBeInTheDocument();
    expect(screen.getAllByText('Факт').length).toBeGreaterThan(0);
    expect(screen.getAllByText('Гипотеза AI').length).toBeGreaterThan(0);
    expect(screen.getByText('Подтверждённая позиция банка по этому событию не найдена.')).toBeInTheDocument();
  });

  it('drops the previous role reasons after switching CFO → CEO', async () => {
    setDemoActorId('demo_cfo');
    const router = renderAt(FEED);
    fireEvent.click(await screen.findByRole('link', { name: 'Синтетическая новость для контрактных тестов' }));
    expect(await screen.findByText('Приоритет для роли:')).toBeInTheDocument();
    expect(screen.getByText(/Итого 7 баллов/)).toBeInTheDocument();

    fireEvent.change(screen.getByRole('combobox'), { target: { value: 'demo_ceo' } });
    // NEWS-WHY-01: the reasons are fetched again for the CEO, the CFO ones never stick.
    expect(await screen.findByText(/Итого 5 баллов/)).toBeInTheDocument();
    expect(screen.getByText('Средняя значимость')).toBeInTheDocument();
    expect(screen.queryByText('Приоритет для роли:')).not.toBeInTheDocument();
    expect(screen.queryByText(/Итого 7 баллов/)).not.toBeInTheDocument();
    expect(screen.queryByText('Высокая значимость')).not.toBeInTheDocument();
    // The CFO ranking is still in history state; it must not come back for CEO.
    expect((router.state.location.state as { ranked?: RankedNews }).ranked?.role).toBe('cfo');
  });

  it('works on a direct link: an article without matches says so honestly', async () => {
    setDemoActorId('demo_cfo');
    const getNews = vi.spyOn(api, 'getNews');
    renderAt(`${FEED}/news/news_demo_fe_undated`);
    expect(await screen.findByText('Текст публикации')).toBeInTheDocument();
    expect(
      await screen.findByText('Совпадений с профилем компании не найдено: новость показана без приоритета.'),
    ).toBeInTheDocument();
    expect(screen.queryByText('Как отбирали эту новость')).not.toBeInTheDocument();
    expect(screen.getByText(/опубликовано дата неизвестна/)).toBeInTheDocument();
    expect(getNews).toHaveBeenCalledWith('news_demo_fe_undated', expect.any(AbortSignal));
  });

  it('NEWS-WHY-01: a direct link shows the same reasons as the feed, labelled as rules, not AI', async () => {
    setDemoActorId('demo_cfo');
    const listNews = vi.spyOn(api, 'listNews');
    const getNewsRanking = vi.spyOn(api, 'getNewsRanking');
    renderAt(`${FEED}/news/${rankedNews.news.news_id}`);
    expect(await screen.findByText('Приоритет для роли:')).toBeInTheDocument();
    expect(screen.getByText(/Итого 7 баллов — это порядок сортировки ленты по правилам, а не вывод AI/)).toBeInTheDocument();
    expect(screen.getByText('Высокая значимость')).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: /Почему новость в ленте компании/ })).toBeInTheDocument();
    expect(screen.getByText(/Подбор по правилам ленты.*Это не вывод\s+AI/)).toBeInTheDocument();
    expect(screen.queryByText(/рассчитываются в ленте/)).not.toBeInTheDocument();
    // NEWS-WHY-02: one request for one article, never paging through the feed.
    expect(getNewsRanking).toHaveBeenCalledTimes(1);
    expect(getNewsRanking).toHaveBeenCalledWith(
      rankedNews.news.news_id,
      { company_id: 'U_DEMO_001' },
      expect.any(AbortSignal),
    );
    expect(listNews).not.toHaveBeenCalled();
  });

  it('NEWS-WHY-02: coming from the feed needs no extra ranking request', async () => {
    setDemoActorId('demo_cfo');
    renderAt(FEED);
    const getNewsRanking = vi.spyOn(api, 'getNewsRanking');
    fireEvent.click(await screen.findByRole('link', { name: 'Синтетическая новость для контрактных тестов' }));
    expect(await screen.findByText('Приоритет для роли:')).toBeInTheDocument();
    expect(getNewsRanking).not.toHaveBeenCalled();
  });

  it('NEWS-WHY-01: an article missing from the feed gets no invented reasons', async () => {
    setDemoActorId('demo_cfo');
    vi.spyOn(api, 'getNewsRanking').mockRejectedValue(new ApiError({ status: 404, code: 'http_404', message: 'x' }));
    renderAt(`${FEED}/news/${rankedNews.news.news_id}`);
    expect(await screen.findByText(/Этой новости нет в текущей ленте компании/)).toBeInTheDocument();
    expect(screen.getByText('Текст публикации')).toBeInTheDocument();
    expect(screen.queryByText('Приоритет для роли:')).not.toBeInTheDocument();
    expect(screen.queryByText('Высокая значимость')).not.toBeInTheDocument();
  });

  it('NEWS-WHY-02: a ranking for another company or role is never shown', async () => {
    setDemoActorId('demo_cfo');
    const foreign = { ...(structuredClone(rankedNews) as RankedNews), company_id: 'U_DEMO_002' };
    vi.spyOn(api, 'getNewsRanking').mockResolvedValueOnce(foreign);
    renderAt(`${FEED}/news/${rankedNews.news.news_id}`);
    expect(await screen.findByText(/Этой новости нет в текущей ленте компании/)).toBeInTheDocument();
    expect(screen.queryByText('Приоритет для роли:')).not.toBeInTheDocument();
  });

  it('NEWS-WHY-01: a failed reasons lookup keeps the article and offers a retry', async () => {
    setDemoActorId('demo_cfo');
    const getNewsRanking = vi.spyOn(api, 'getNewsRanking').mockRejectedValueOnce(new NetworkError());
    renderAt(`${FEED}/news/${rankedNews.news.news_id}`);
    expect(await screen.findByText('Текст публикации')).toBeInTheDocument();
    fireEvent.click(await screen.findByRole('button', { name: /Повторить/ }));
    expect(await screen.findByText('Приоритет для роли:')).toBeInTheDocument();
    expect(getNewsRanking).toHaveBeenCalledTimes(2);
  });

  it('shows not found for an unknown article', async () => {
    setDemoActorId('demo_cfo');
    renderAt(`${FEED}/news/news_missing`);
    expect(await screen.findByText('Не найдено')).toBeInTheDocument();
  });
});

describe('news import (FE-IMPORT)', () => {
  const URL_CBR = 'https://www.cbr.ru/press/event/?id=1';

  async function openFeed(feed: NewsPage = page([ranked('n1')], 1)) {
    setDemoActorId('demo_cfo');
    const listNews = vi.spyOn(api, 'listNews').mockResolvedValue(feed);
    renderAt(FEED);
    await screen.findByRole('heading', { name: 'Проанализировать свою новость' });
    return listNews;
  }

  function submit(url: string) {
    fireEvent.change(screen.getByRole('textbox', { name: 'Ссылка на статью' }), { target: { value: url } });
    fireEvent.click(screen.getByRole('button', { name: 'Загрузить' }));
  }

  const imported = { ...ranked('imp_1').news, title: 'Статья ЦБ' };

  it.each([
    [true, 'Новость загружена'],
    [false, 'Эта новость уже была загружена'],
  ])('created=%s: shows the result, links to the article and reloads the feed', async (created, text) => {
    const listNews = await openFeed();
    await screen.findByText('Новость n1');
    const importNews = vi.spyOn(api, 'importNews').mockResolvedValue({ item: imported, created });
    submit(`  ${URL_CBR} `);

    expect(await screen.findByText(`${text}:`)).toBeInTheDocument();
    expect(importNews).toHaveBeenCalledTimes(1);
    expect(importNews.mock.calls[0]![0]).toEqual({ url: URL_CBR });
    expect(screen.getByRole('link', { name: 'Открыть и проанализировать →' })).toHaveAttribute(
      'href',
      '/companies/U_DEMO_001/news/imp_1',
    );
    await vi.waitFor(() => expect(listNews).toHaveBeenCalledTimes(2));
    expect(screen.getByText(/появится в ней, если подходит компании/)).toBeInTheDocument();
  });

  it.each([
    [new ApiError({ status: 403, code: 'http_403', message: 'Доступ запрещён' }), 'Этот источник пока не поддерживается'],
    [new ApiError({ status: 422, code: 'validation_error', message: 'x' }), 'Проверьте ссылку'],
    [new ApiError({ status: 502, code: 'http_502', message: 'x' }), 'Не удалось получить статью с сайта источника'],
    [new ApiError({ status: 503, code: 'http_503', message: 'x' }), 'Сервис временно недоступен'],
    [new NetworkError(), 'Нет связи с сервером'],
  ])('shows a Russian error for %s without reloading the feed', async (error, title) => {
    const listNews = await openFeed();
    vi.spyOn(api, 'importNews').mockRejectedValue(error);
    submit(URL_CBR);
    const alert = await screen.findByRole('alert');
    expect(within(alert).getByText(title)).toBeInTheDocument();
    expect(alert.textContent).not.toMatch(/http_|validation_error|\b\d{3}\b/);
    expect(screen.queryByText(/Новость загружена/)).not.toBeInTheDocument();
    expect(listNews).toHaveBeenCalledTimes(1);
    expect(screen.getByRole('button', { name: 'Загрузить' })).toBeEnabled();
  });

  it.each([
    ['', 'Вставьте ссылку на статью'],
    ['   ', 'Вставьте ссылку на статью'],
    ['http://www.cbr.ru/x', 'Ссылка должна начинаться с https://'],
    ['cbr.ru/x', 'Ссылка должна начинаться с https://'],
  ])('validates %j on the client', async (url, message) => {
    await openFeed();
    const importNews = vi.spyOn(api, 'importNews');
    submit(url);
    expect(await screen.findByRole('alert')).toHaveTextContent(message);
    expect(importNews).not.toHaveBeenCalled();
  });

  it('sends one request on a double click and disables the button meanwhile', async () => {
    await openFeed();
    let resolve!: (value: { item: typeof imported; created: boolean }) => void;
    const importNews = vi
      .spyOn(api, 'importNews')
      .mockReturnValue(new Promise((r) => (resolve = r)));
    fireEvent.change(screen.getByRole('textbox', { name: 'Ссылка на статью' }), { target: { value: URL_CBR } });
    const button = screen.getByRole('button', { name: 'Загрузить' });
    fireEvent.click(button);
    fireEvent.click(button);
    expect(importNews).toHaveBeenCalledTimes(1);
    expect(screen.getByRole('button', { name: 'Загружаем…' })).toBeDisabled();
    resolve({ item: imported, created: true });
    expect(await screen.findByText('Новость загружена:')).toBeInTheDocument();
  });

  it('is visible on an empty feed and the empty state points to it', async () => {
    await openFeed(page([], 0));
    expect(await screen.findByText('Новостей для компании пока нет')).toBeInTheDocument();
    expect(screen.getByText(/Свою статью можно загрузить по ссылке выше/)).toBeInTheDocument();
    expect(screen.getByText(/Сейчас поддерживаются статьи с сайта Банка России \(cbr\.ru\)/)).toBeInTheDocument();
  });

  it('fixtures mode: says it is synthetic and never fakes a success', async () => {
    await openFeed();
    expect(screen.getByText(/Синтетический режим: статьи из интернета не загружаются/)).toBeInTheDocument();
    submit(URL_CBR);
    const alert = await screen.findByRole('alert');
    expect(within(alert).getByText('Не удалось получить статью с сайта источника')).toBeInTheDocument();
    expect(within(alert).getByText(/режиме синтетических фикстур/)).toBeInTheDocument();
  });
});
