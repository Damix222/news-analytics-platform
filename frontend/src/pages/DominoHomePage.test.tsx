import { fireEvent, render, screen, within } from '@testing-library/react';
import { RouterProvider, createMemoryRouter } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';
import companyFull from '../../../data/fixtures/contracts/v0.2/company-full.json';
import rankedNews from '../../../data/fixtures/contracts/v0.2/ranked-news.json';
import { api } from '../api';
import type { CompanyProfile, RankedNews, RelevanceLevel } from '../api/types';
import { setDemoActorId } from '../demoActor';

vi.mock('../config', () => ({
  config: { apiBaseUrl: '', mode: 'fixtures', demoActorId: null },
  readConfig: vi.fn(),
}));

const { routes } = await import('../routes');
const { mergeFeeds, shortCompanyName } = await import('./DominoHomePage');

const company = (id: string, name: string): CompanyProfile => ({
  ...(structuredClone(companyFull) as CompanyProfile),
  company_id: id,
  display_name: name,
});

const ranked = (id: string, level: RelevanceLevel, score: number, topics: string[] = []): RankedNews => {
  const base = structuredClone(rankedNews) as RankedNews;
  return {
    ...base,
    relevance_level: level,
    rank_score: score,
    news: { ...base.news, news_id: id, title: `Новость ${id}`, topics },
  };
};

const A = company('U_A', 'Синтетическая компания U_A · Транспорт');
const B = company('U_B', 'Синтетическая компания U_B · Ритейл');

function mockData(feeds: Record<string, RankedNews[] | Error>, companies: CompanyProfile[] = [A, B]) {
  vi.spyOn(api, 'listCompanies').mockResolvedValue({ items: companies, total: companies.length, limit: 20, offset: 0 });
  vi.spyOn(api, 'listNews').mockImplementation(async ({ company_id }) => {
    const items = feeds[company_id]!;
    if (items instanceof Error) throw items;
    return {
      items,
      total: items.length,
      limit: 10,
      offset: 0,
      ranking_as_of: '2026-10-20T12:00:00+03:00',
      ranking_version: 'ranker_v1',
    };
  });
}

function renderHome() {
  setDemoActorId('demo_cfo');
  render(<RouterProvider router={createMemoryRouter(routes, { initialEntries: ['/domino'] })} />);
}

afterEach(() => vi.restoreAllMocks());

describe('domino overview', () => {
  it('merges feeds by news, the most relevant first, keeping every company', () => {
    const events = mergeFeeds([
      { company: A, items: [ranked('n1', 'medium', 5), ranked('n2', 'low', 1)] },
      { company: B, items: [ranked('n1', 'high', 9), ranked('n3', 'high', 7)] },
    ]);
    expect(events.map((e) => e.news.news_id)).toEqual(['n1', 'n3', 'n2']);
    expect(events[0]!.entries.map((e) => e.company.company_id)).toEqual(['U_B', 'U_A']);
  });

  it('shortens synthetic names for the tabs', () => {
    expect(shortCompanyName('Синтетическая компания U_10101 · Розничная торговля')).toBe('U_10101');
    expect(shortCompanyName('ООО Ромашка')).toBe('ООО Ромашка');
  });

  it('counts high relevance only from loaded data and opens the analysis from each event', async () => {
    mockData({
      U_A: [ranked('n1', 'high', 9, ['transport']), ranked('n2', 'low', 1, ['retail'])],
      U_B: [ranked('n1', 'medium', 5, ['transport'])],
    });
    renderHome();
    const feed = within(await screen.findByRole('region', { name: 'Главное для ваших компаний' }));
    expect(
      feed.getByText(/^1 событие высокой значимости · по 2 компаниям, до 10 новостей у каждой · лента на/),
    ).toBeInTheDocument();
    // The pill speaks of the demo role only: the client cannot tell synthetic data from case data.
    expect(screen.getByText('Демо-доступ')).toBeInTheDocument();
    expect(screen.queryByText(/Демо-данные/)).not.toBeInTheDocument();
    // Only the leading high event is marked as the main one, so the highlight explains itself.
    const [first, second] = feed.getAllByRole('article');
    expect(first).toHaveTextContent(/^Главное событие · самое значимое в ленте/);
    expect(second).not.toHaveTextContent('Главное событие');
    const actions = feed.getAllByRole('link', { name: 'Разобрать событие' });
    expect(actions).toHaveLength(2);
    expect(actions[0]).toHaveAttribute('href', '/companies/U_A/news/n1');
    // The shared event links to each company's view of it.
    const chips = within(feed.getAllByRole('list', { name: 'Для каких компаний' })[0]!);
    expect(chips.getByRole('link', { name: 'U_B' })).toHaveAttribute('href', '/companies/U_B/news/n1');
  });

  it('does not claim high relevance when there is none', async () => {
    mockData({ U_A: [ranked('n2', 'low', 1)], U_B: [] });
    renderHome();
    const feed = within(await screen.findByRole('region', { name: 'Главное для ваших компаний' }));
    expect(feed.getByText(/^Событий высокой значимости нет/)).toBeInTheDocument();
    expect(feed.queryByText(/Главное событие/)).not.toBeInTheDocument();
    expect(screen.queryByText(/[1-9] событи\S* высокой значимости/)).not.toBeInTheDocument();
  });

  it('filters by company tab and by the topics present', async () => {
    mockData({
      U_A: [ranked('n1', 'high', 9, ['transport']), ranked('n2', 'low', 1, ['retail'])],
      U_B: [ranked('n3', 'medium', 5, ['regulation'])],
    });
    renderHome();
    const feed = within(await screen.findByRole('region', { name: 'Главное для ваших компаний' }));
    expect(feed.getAllByRole('article')).toHaveLength(3);

    fireEvent.click(feed.getByRole('button', { name: 'Высокая значимость' }));
    expect(feed.getAllByRole('article')).toHaveLength(1);

    fireEvent.click(screen.getByRole('button', { name: 'U_B' }));
    expect(feed.getByText('Под этот фильтр новостей нет')).toBeInTheDocument();
    // Only topics of the chosen company are offered.
    expect(feed.queryByRole('option', { name: 'Транспорт и грузоперевозки' })).not.toBeInTheDocument();
    fireEvent.change(feed.getByLabelText('Тема'), { target: { value: 'regulation' } });
    expect(feed.getAllByRole('article')).toHaveLength(1);
    fireEvent.click(feed.getByRole('button', { name: 'Все' }));
    expect(feed.getAllByRole('article')).toHaveLength(1);
  });

  it('shows six events at a time and opens the rest on request', async () => {
    mockData({ U_A: Array.from({ length: 8 }, (_, i) => ranked(`n${i}`, 'low', 8 - i)), U_B: [] });
    renderHome();
    const feed = within(await screen.findByRole('region', { name: 'Главное для ваших компаний' }));
    expect(feed.getAllByRole('article')).toHaveLength(6);
    fireEvent.click(feed.getByRole('button', { name: 'Показать ещё 2' }));
    expect(feed.getAllByRole('article')).toHaveLength(8);
    expect(feed.queryByRole('button', { name: /Показать ещё/ })).not.toBeInTheDocument();
  });

  it('loads the feed of every listed company, so a high event of the seventh one is counted', async () => {
    const many = Array.from({ length: 7 }, (_, i) => company(`U_${i + 1}`, `Фирма ${i + 1}`));
    const feeds = Object.fromEntries(many.map((c) => [c.company_id, [] as RankedNews[]]));
    feeds.U_7 = [ranked('n7', 'high', 9)];
    mockData(feeds, many);
    renderHome();
    const feed = within(await screen.findByRole('region', { name: 'Главное для ваших компаний' }));
    expect(
      feed.getByText(/^1 событие высокой значимости · по 7 компаниям, до 10 новостей у каждой/),
    ).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Фирма 7' })).toBeInTheDocument();
  });

  it("orders a company tab by that company's own score, not by the best score across companies", async () => {
    mockData({
      U_A: [ranked('a', 'high', 99)],
      U_B: [ranked('a', 'high', 2), ranked('b', 'high', 80)],
    });
    renderHome();
    const feed = within(await screen.findByRole('region', { name: 'Главное для ваших компаний' }));
    const titles = () => feed.getAllByRole('heading', { level: 3 }).map((h) => h.textContent);
    expect(titles()).toEqual(['Новость a', 'Новость b']);
    fireEvent.click(screen.getByRole('button', { name: 'U_B' }));
    expect(titles()).toEqual(['Новость b', 'Новость a']);
  });

  it('claims one ranking time only when every loaded feed agrees', async () => {
    vi.spyOn(api, 'listCompanies').mockResolvedValue({ items: [A, B], total: 2, limit: 20, offset: 0 });
    vi.spyOn(api, 'listNews').mockImplementation(async ({ company_id }) => ({
      items: [ranked(`n-${company_id}`, 'low', 1)],
      total: 1,
      limit: 10,
      offset: 0,
      ranking_as_of: company_id === 'U_A' ? '2026-10-21T09:30:00+00:00' : '2026-10-21T12:00:00+03:00',
      ranking_version: 'ranker_v1',
    }));
    renderHome();
    const feed = within(await screen.findByRole('region', { name: 'Главное для ваших компаний' }));
    expect(feed.getByText(/самая свежая лента на 21 октября 2026 г\. в 12:30/)).toBeInTheDocument();
    expect(feed.queryByText(/· лента на/)).not.toBeInTheDocument();
  });

  it('names a company whose feed failed and still shows the others', async () => {
    mockData({ U_A: [ranked('n1', 'high', 9)], U_B: new Error('boom') });
    renderHome();
    expect(await screen.findByRole('alert')).toHaveTextContent(
      'Не удалось загрузить ленту: Синтетическая компания U_B',
    );
    expect(screen.getAllByRole('article')).toHaveLength(1);
  });
});
