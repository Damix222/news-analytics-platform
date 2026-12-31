import { render, screen, within } from '@testing-library/react';
import { RouterProvider, createMemoryRouter } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';
import companyFull from '../../../data/fixtures/contracts/v0.2/company-full.json';
import rankedNews from '../../../data/fixtures/contracts/v0.2/ranked-news.json';
import { api } from '../api';
import { NetworkError } from '../api/errors';
import type { CompanyProfile, NewsPage, RankedNews } from '../api/types';
import { avatarLetter } from '../components/CompanyAvatar';
import { setDemoActorId } from '../demoActor';

vi.mock('../config', () => ({
  config: { apiBaseUrl: '', mode: 'fixtures', demoActorId: null },
  readConfig: vi.fn(),
}));

const { routes } = await import('../routes');

function renderHome() {
  render(<RouterProvider router={createMemoryRouter(routes, { initialEntries: ['/'] })} />);
}

const company = (id: string, name: string): CompanyProfile => ({
  ...(structuredClone(companyFull) as CompanyProfile),
  company_id: id,
  display_name: name,
  is_large_business: true,
});

const feed = (companyId: string, title: string): NewsPage => {
  const base = structuredClone(rankedNews) as RankedNews;
  return {
    items: [{ ...base, company_id: companyId, news: { ...base.news, news_id: `n-${companyId}`, title } }],
    total: 1,
    limit: 1,
    offset: 0,
    ranking_as_of: '2026-10-20T12:00:00+03:00',
    ranking_version: 'ranker_v1',
  };
};

afterEach(() => {
  vi.restoreAllMocks();
});

describe('Alfa-Business home', () => {
  it('leads to the Domino section from the main screen', () => {
    setDemoActorId('demo_cfo');
    renderHome();
    // Promo tile in the hero block, next to the permanent sidebar item.
    const promo = screen.getByRole('link', { name: /^новоеЭффект Домино/ });
    expect(promo).toHaveAttribute('href', '/domino');
    expect(screen.getByRole('link', { name: 'Открыть раздел «Эффект Домино»' })).toHaveAttribute('href', '/domino');
  });

  it('shows no account figures: bank blocks are context only', () => {
    setDemoActorId('demo_cfo');
    renderHome();
    expect(screen.getByText('Счета в демо не подключены, суммы не показываются.')).toBeInTheDocument();
    expect(document.querySelector('.hero')!.textContent).not.toMatch(/\d/);
  });

  it('previews the top news of each available company', async () => {
    setDemoActorId('demo_cfo');
    vi.spyOn(api, 'listCompanies').mockResolvedValue({
      items: [company('U_A', 'Альфа Торг'), company('U_B', 'Бета Строй'), company('U_C', 'Гамма'), company('U_D', 'Дельта')],
      total: 4,
      limit: 20,
      offset: 0,
    });
    const listNews = vi.spyOn(api, 'listNews').mockImplementation(async ({ company_id }) => {
      if (company_id === 'U_B') throw new NetworkError();
      if (company_id === 'U_C') return { ...feed('U_C', ''), items: [], total: 0 };
      return feed(company_id, `Новость для ${company_id}`);
    });
    renderHome();

    const widget = await screen.findByRole('region', { name: 'Эффект Домино' });
    expect(await within(widget).findByRole('link', { name: 'Новость для U_A' })).toHaveAttribute(
      'href',
      '/companies/U_A/news/n-U_A',
    );
    expect(within(widget).getByText('Высокая значимость')).toBeInTheDocument();
    expect(within(widget).getByRole('link', { name: 'Альфа Торг' })).toHaveAttribute('href', '/companies/U_A');
    // One failing feed does not hide the others.
    expect(within(widget).getByText('Ленту не удалось загрузить, откройте компанию.')).toBeInTheDocument();
    expect(within(widget).getByText('Новостей для компании пока нет.')).toBeInTheDocument();
    // Only the first three companies are previewed; the rest are a link away.
    expect(within(widget).queryByText('Дельта')).not.toBeInTheDocument();
    expect(within(widget).getByRole('link', { name: /Все компании: 4/ })).toHaveAttribute('href', '/domino');
    expect(listNews).toHaveBeenCalledTimes(3);
    expect(listNews).toHaveBeenCalledWith({ company_id: 'U_A', limit: 1, offset: 0 }, expect.anything());
  });

  it('asks for a role inside the widget without an actor', async () => {
    setDemoActorId(null);
    renderHome();
    const widget = screen.getByRole('region', { name: 'Эффект Домино' });
    expect(await within(widget).findByText('Выберите демо-роль')).toBeInTheDocument();
  });

  it('says so when no large company is available', async () => {
    setDemoActorId('demo_cfo');
    renderHome();
    // Shared fixtures have is_large_business=null, so large_only=true returns nothing.
    expect(await screen.findByText('Нет компаний с выручкой больше 15 млрд ₽, доступных этой роли.')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Все доступные компании' })).toHaveAttribute('href', '/domino');
  });
});

describe('avatarLetter', () => {
  it('skips legal forms and generic words', () => {
    expect(avatarLetter('ООО «Город Нагатино»')).toBe('Г');
    expect(avatarLetter('Синтетическая компания U_10101 · Розничная торговля')).toBe('Р');
    expect(avatarLetter('Синтетическая компания 001')).toBe('С');
    expect(avatarLetter('компания')).toBe('К');
  });
});
