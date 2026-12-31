import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { RouterProvider, createMemoryRouter } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';
import graphResponse from '../../../data/fixtures/contracts/v0.2/graph-response.json';
import { api } from '../api';
import { ApiError, NetworkError } from '../api/errors';
import type { GraphEdge, GraphNode, GraphResponse } from '../api/types';
import { setDemoActorId } from '../demoActor';

vi.mock('../config', () => ({
  config: { apiBaseUrl: '', mode: 'fixtures', demoActorId: null },
  readConfig: vi.fn(),
}));

const { routes } = await import('../routes');
const { IMPACT_DISCLAIMER, PAYMENTS_DISCLAIMER } = await import('./DominoPage');

const GRAPH = '/companies/U_DEMO_001/graph';
// Testing Library normalises no-break spaces to spaces.
const EXACT = '999 999 999 999 999 999 999 999 999 999,00000001 ₽';

function renderAt(path: string) {
  const router = createMemoryRouter(routes, { initialEntries: [path] });
  render(<RouterProvider router={router} />);
  return router;
}

const base = () => structuredClone(graphResponse) as GraphResponse;

const node = (id: string, extra: Partial<GraphNode> = {}): GraphNode => ({
  node_id: id,
  company_id: id,
  display_name: `Компания ${id}`,
  profile_available: true,
  group_id: null,
  attention: 'not_assessed',
  reason_refs: [],
  ...extra,
});

const edge = (id: string, payer: string, beneficiary: string, extra: Partial<GraphEdge> = {}): GraphEdge => ({
  edge_id: id,
  source_node_id: payer,
  target_node_id: beneficiary,
  pay_amount: '1000.50',
  pay_count: 4,
  record_count: 2,
  is_intra_group: null,
  source: 'payments_csv',
  reason_refs: [],
  ...extra,
});

/** Center U_DEMO_001 with three counterparties covering is_intra_group true/false/null. */
function richGraph(): GraphResponse {
  return {
    ...base(),
    nodes: [
      node('U_DEMO_001', { display_name: 'Синтетическая компания 001', group_id: 'G1' }),
      node('U_SAME', { group_id: 'G1' }),
      node('U_OTHER', { group_id: 'G2' }),
      node('U_UNKNOWN', { display_name: 'Контрагент U_UNKNOWN', profile_available: false }),
    ],
    edges: [
      edge('e_same', 'U_SAME', 'U_DEMO_001', { is_intra_group: true }),
      edge('e_other', 'U_DEMO_001', 'U_OTHER', { is_intra_group: false }),
      edge('e_unknown', 'U_DEMO_001', 'U_UNKNOWN', { is_intra_group: null }),
    ],
    returned_edges: 3,
  };
}

const card = () => screen.getByRole('complementary', { name: 'Карточка на графе' });
const selectEdge = (label: string) => fireEvent.click(screen.getByRole('button', { name: label }));

afterEach(() => {
  vi.restoreAllMocks();
  window.sessionStorage.clear();
});

describe('Domino financial graph', () => {
  it('requests scope=company without analysis_id and shows the graph with disclaimers', async () => {
    setDemoActorId('demo_ceo');
    const spy = vi.spyOn(api, 'getCompanyGraph').mockResolvedValue(base());
    renderAt(GRAPH);

    expect(screen.getByText('Загружаем финансовый граф…')).toBeInTheDocument();
    expect(
      await screen.findByRole('heading', { name: 'Альфа-Эффект Домино: Синтетическая компания 001' }),
    ).toBeInTheDocument();
    expect(spy).toHaveBeenCalledTimes(1);
    expect(spy.mock.calls[0]![0]).toBe('U_DEMO_001');
    expect(spy.mock.calls[0]![1]).toEqual({ scope: 'company', limit: 10 });

    expect(screen.getByText(PAYMENTS_DISCLAIMER)).toBeInTheDocument();
    expect(screen.getByText(new RegExp(IMPACT_DISCLAIMER))).toBeInTheDocument();
    expect(screen.getByText(/Синтетические данные: граф построен по вымышленным платежам/)).toBeInTheDocument();
    expect(screen.getByText(/Показаны все наблюдаемые связи компании: 1 связь/)).toBeInTheDocument();
    expect(screen.getByText(/Подсветка по результатам AI-анализа на графе пока не подключена/)).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'К ленте компании' })).toHaveAttribute('href', '/companies/U_DEMO_001');

    // The exact decimal amount is in the list; nodes are on the canvas.
    const table = screen.getByRole('table');
    expect(within(table).getByText(EXACT)).toBeInTheDocument();
    expect(document.querySelector('.react-flow__node[data-id="U_DEMO_001"]')).not.toBeNull();
    expect(document.querySelector('.react-flow__node[data-id="U_DEMO_MISSING"]')).not.toBeNull();

    // No risk wording about links.
    const text = (document.querySelector('.page')?.textContent ?? '').toLowerCase();
    for (const word of ['поставщик', 'покупател', 'партнёр', 'зависимая', 'риск']) expect(text).not.toContain(word);
  });

  it('shows an honest empty state for 200 with no edges', async () => {
    setDemoActorId('demo_ceo');
    vi.spyOn(api, 'getCompanyGraph').mockResolvedValue({
      ...base(),
      nodes: [base().nodes[0]!],
      edges: [],
      returned_edges: 0,
    });
    renderAt(GRAPH);
    expect(await screen.findByText('Наблюдаемых платёжных связей для отображения нет')).toBeInTheDocument();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    expect(screen.queryByRole('table')).not.toBeInTheDocument();
  });

  it('shows 503 as unavailable data, not as an empty graph, and retries', async () => {
    setDemoActorId('demo_ceo');
    const spy = vi
      .spyOn(api, 'getCompanyGraph')
      .mockRejectedValueOnce(new ApiError({ status: 503, code: 'catalog_unavailable', message: 'x' }))
      .mockResolvedValueOnce(base());
    renderAt(GRAPH);

    const alert = await screen.findByRole('alert');
    expect(within(alert).getByText('Финансовые данные на сервере временно недоступны')).toBeInTheDocument();
    expect(within(alert).getByText(/Это не значит, что у компании нет связей/)).toBeInTheDocument();
    expect(screen.queryByText('Наблюдаемых платёжных связей для отображения нет')).not.toBeInTheDocument();

    fireEvent.click(within(alert).getByRole('button', { name: 'Повторить' }));
    expect(await screen.findByRole('table')).toBeInTheDocument();
    expect(spy).toHaveBeenCalledTimes(2);
  });

  it.each([
    [new ApiError({ status: 403, code: 'company_access_denied', message: 'x' }), 'Нет доступа'],
    [new ApiError({ status: 404, code: 'company_not_found', message: 'x' }), 'Компания не найдена'],
    [
      new ApiError({ status: 409, code: 'graph_analysis_overlay_not_enabled', message: 'x' }),
      'Подсветка графа по анализу пока недоступна',
    ],
    [
      new ApiError({ status: 409, code: 'group_analysis_not_enabled', message: 'x' }),
      'Групповой анализ пока недоступен',
    ],
    [new NetworkError(), 'Нет связи с сервером'],
  ])('shows a Russian error for %s', async (error, title) => {
    setDemoActorId('demo_ceo');
    vi.spyOn(api, 'getCompanyGraph').mockRejectedValue(error);
    renderAt(GRAPH);
    const alert = await screen.findByRole('alert');
    expect(within(alert).getByText(title)).toBeInTheDocument();
    expect(within(alert).getByRole('button', { name: 'Повторить' })).toBeInTheDocument();
    expect(screen.queryByRole('table')).not.toBeInTheDocument();
  });

  it('loads more links with a larger limit and stops at 100', async () => {
    setDemoActorId('demo_ceo');
    const more = { ...richGraph(), has_more: true };
    const spy = vi.spyOn(api, 'getCompanyGraph').mockResolvedValue(more);
    renderAt(GRAPH);

    expect(await screen.findByText(/Показаны 3 связи с наибольшей суммой платежей/)).toBeInTheDocument();
    for (const limit of [25, 50, 100]) {
      fireEvent.click(screen.getByRole('button', { name: 'Показать больше' }));
      await vi.waitFor(() => expect(spy.mock.calls.at(-1)![1]).toEqual({ scope: 'company', limit }));
      await vi.waitFor(() => expect(screen.queryByRole('button', { name: 'Загружаем…' })).not.toBeInTheDocument());
    }
    expect(screen.queryByRole('button', { name: 'Показать больше' })).not.toBeInTheDocument();
    expect(screen.getByText(/Интерфейс показывает не больше 100 связей/)).toBeInTheDocument();
    // The graph stayed on screen while loading more.
    expect(screen.getByRole('table')).toBeInTheDocument();
  });

  it('opens the link card with exact amount and group semantics, closes by button and Esc', async () => {
    setDemoActorId('demo_cfo');
    vi.spyOn(api, 'getCompanyGraph').mockResolvedValue({
      ...richGraph(),
      edges: [
        ...richGraph().edges.slice(1),
        edge('e_same', 'U_SAME', 'U_DEMO_001', {
          is_intra_group: true,
          pay_amount: '999999999999999999999999999999.00000001',
          pay_count: 7,
          record_count: 3,
        }),
      ],
    });
    renderAt(GRAPH);
    await screen.findByRole('table');

    selectEdge('Компания U_SAME → Синтетическая компания 001');
    let c = card();
    expect(within(c).getByRole('heading', { name: 'Наблюдаемые платежи' })).toBeInTheDocument();
    expect(within(c).getByText('Кто платит').nextSibling).toHaveTextContent('Компания U_SAME');
    expect(within(c).getByText('Кто получает').nextSibling).toHaveTextContent('Синтетическая компания 001');
    expect(within(c).getByText(EXACT)).toBeInTheDocument();
    expect(within(c).getByText('Операций').nextSibling).toHaveTextContent('7');
    expect(within(c).getByText('Строк в выгрузке').nextSibling).toHaveTextContent('3');
    expect(
      within(c).getByText('Обе компании из одной группы. Это не перевод между своими счетами'),
    ).toBeInTheDocument();
    expect(within(c).getByText('платёжные данные кейса')).toBeInTheDocument();

    fireEvent.click(within(c).getByRole('button', { name: 'Закрыть карточку' }));
    expect(screen.queryByRole('complementary', { name: 'Карточка на графе' })).not.toBeInTheDocument();

    selectEdge('Синтетическая компания 001 → Компания U_OTHER');
    expect(within(card()).getByText('Разные группы компаний')).toBeInTheDocument();
    selectEdge('Синтетическая компания 001 → Контрагент U_UNKNOWN');
    c = card();
    expect(within(c).getByText('Принадлежность к группе неизвестна')).toBeInTheDocument();

    fireEvent.keyDown(document, { key: 'Escape' });
    expect(screen.queryByRole('complementary', { name: 'Карточка на графе' })).not.toBeInTheDocument();
  });

  it('opens the company card from the canvas and from a link card', async () => {
    setDemoActorId('demo_ceo');
    vi.spyOn(api, 'getCompanyGraph').mockResolvedValue(richGraph());
    renderAt(GRAPH);
    await screen.findByRole('table');

    fireEvent.click(document.querySelector('.react-flow__node[data-id="U_UNKNOWN"]')!);
    let c = card();
    expect(within(c).getByRole('heading', { name: 'Контрагент U_UNKNOWN' })).toBeInTheDocument();
    expect(within(c).getByText('Подробный профиль контрагента недоступен')).toBeInTheDocument();
    expect(within(c).getByText('группа неизвестна')).toBeInTheDocument();
    expect(within(c).queryByRole('link')).not.toBeInTheDocument();
    expect(
      within(c).getByRole('button', { name: 'Синтетическая компания 001 → Контрагент U_UNKNOWN' }),
    ).toBeInTheDocument();

    // From a link card to its payer.
    selectEdge('Компания U_SAME → Синтетическая компания 001');
    fireEvent.click(within(card()).getByRole('button', { name: 'Компания U_SAME' }));
    c = card();
    expect(within(c).getByRole('heading', { name: 'Компания U_SAME' })).toBeInTheDocument();
    expect(within(c).getByText('G1')).toBeInTheDocument();
    expect(within(c).getByRole('link', { name: 'Лента компании →' })).toHaveAttribute('href', '/companies/U_SAME');
    expect(within(c).getByRole('link', { name: 'Финансовые связи компании →' })).toHaveAttribute(
      'href',
      '/companies/U_SAME/graph',
    );
  });

  it('sums up who pays the company and whom it pays, and opens a company from the summary', async () => {
    setDemoActorId('demo_ceo');
    vi.spyOn(api, 'getCompanyGraph').mockResolvedValue({
      ...richGraph(),
      edges: [
        edge('e_same', 'U_SAME', 'U_DEMO_001', { pay_amount: '1500000.00' }),
        edge('e_other', 'U_DEMO_001', 'U_OTHER', { pay_amount: '2000000.00' }),
        edge('e_unknown', 'U_DEMO_001', 'U_UNKNOWN', { pay_amount: '500000.00' }),
      ],
    });
    renderAt(GRAPH);
    const summary = await screen.findByRole('region', { name: 'Сводка по связям' });
    expect(within(summary).getByText('Получено по показанным связям').nextSibling).toHaveTextContent('1,5 млн ₽');
    expect(within(summary).getByText('Заплачено по показанным связям').nextSibling).toHaveTextContent('2,5 млн ₽');
    // Above the scheme: the same totals and the real number of counterparties on it.
    const head = screen.getByRole('region', { name: 'Итоги по схеме' });
    expect(head).toHaveTextContent(/Входящие платежи\s*1,5 млн ₽\s*от 1 контрагента/);
    expect(head).toHaveTextContent(/Исходящие платежи\s*2,5 млн ₽\s*к 2 контрагентам/);
    const center = document.querySelector('.react-flow__node[data-id="U_DEMO_001"]')!;
    expect(center).toHaveTextContent(/Сальдо по показанным связям\s*−1 млн ₽/);
    const recipients = within(summary).getByRole('heading', {
      name: 'Больше всего получают от компании',
    }).parentElement!;
    const rows = within(recipients).getAllByRole('button');
    expect(rows.map((b) => b.textContent!.replace(/\u00a0/g, ' '))).toEqual([
      'Компания U_OTHER2 млн ₽',
      'Контрагент U_UNKNOWN500 тыс. ₽',
    ]);

    fireEvent.click(rows[0]!);
    const c = card();
    expect(within(c).getByRole('heading', { name: 'Компания U_OTHER' })).toBeInTheDocument();
    expect(within(c).getByText('Получает от компании')).toBeInTheDocument();
    // Tiles carry the money, not ids.
    const tile = document.querySelector('.react-flow__node[data-id="U_OTHER"]')!;
    expect(tile).toHaveTextContent('2 млн ₽');
    expect(tile).toHaveTextContent('получает от компании');
  });

  it('marks sums as partial while the backend has more links, at limit 10 and at the 100 cap', async () => {
    setDemoActorId('demo_ceo');
    const spy = vi.spyOn(api, 'getCompanyGraph').mockResolvedValue({ ...richGraph(), has_more: true });
    renderAt(GRAPH);
    const summary = await screen.findByRole('region', { name: 'Сводка по связям' });
    const partial = /Показаны не все связи компании, поэтому суммы неполные/;
    expect(within(summary).getByText(partial)).toBeInTheDocument();
    expect(within(summary).getByText('Получено по показанным связям')).toBeInTheDocument();
    const center = document.querySelector('.react-flow__node[data-id="U_DEMO_001"]')!;
    expect(center).toHaveTextContent('Не все связи: суммы неполные');
    // The balance is never shown without saying it covers only the links on the scheme.
    expect(center).toHaveTextContent(/Сальдо\s*по показанным связям/);
    const head = screen.getByRole('region', { name: 'Итоги по схеме' });
    expect(within(head).getAllByText('по показанным связям')).toHaveLength(2);
    fireEvent.click(center);
    expect(within(card()).getByText(partial)).toBeInTheDocument();
    expect(within(card()).getByText('U_DEMO_001')).toBeInTheDocument();

    for (const limit of [25, 50, 100]) {
      fireEvent.click(screen.getByRole('button', { name: 'Показать больше' }));
      await vi.waitFor(() => expect(spy.mock.calls.at(-1)![1]).toEqual({ scope: 'company', limit }));
      await vi.waitFor(() => expect(screen.queryByRole('button', { name: 'Загружаем…' })).not.toBeInTheDocument());
    }
    // At the cap the backend still has more: the warning stays.
    expect(screen.getByText(/Интерфейс показывает не больше 100 связей/)).toBeInTheDocument();
    expect(within(screen.getByRole('region', { name: 'Сводка по связям' })).getByText(partial)).toBeInTheDocument();
  });

  it('says the sums are complete when every link is shown', async () => {
    setDemoActorId('demo_ceo');
    vi.spyOn(api, 'getCompanyGraph').mockResolvedValue({ ...richGraph(), has_more: false });
    renderAt(GRAPH);
    await screen.findByRole('region', { name: 'Сводка по связям' });
    expect(screen.queryByText(/суммы неполные/)).not.toBeInTheDocument();
    expect(document.querySelector('.react-flow__node[data-id="U_DEMO_001"]')).toHaveTextContent('по показанным связям');
  });

  it('warns about links to nodes the backend did not send', async () => {
    setDemoActorId('demo_ceo');
    const data = richGraph();
    data.edges.push(edge('e_lost', 'U_DEMO_001', 'U_GHOST'));
    vi.spyOn(api, 'getCompanyGraph').mockResolvedValue(data);
    renderAt(GRAPH);
    expect(
      await screen.findByText(/Не показано связей: 1. Сервер не прислал данные об их участниках/),
    ).toBeInTheDocument();
    expect(screen.queryByText(/U_GHOST/)).not.toBeInTheDocument();
  });

  it('switching company aborts the old request and never shows the stale graph', async () => {
    setDemoActorId('demo_ceo');
    let firstSignal: AbortSignal | undefined;
    const second: GraphResponse = {
      ...richGraph(),
      center_company_id: 'U_SAME',
      nodes: [node('U_SAME', { display_name: 'Вторая компания' }), node('U_OTHER')],
      edges: [edge('e2', 'U_SAME', 'U_OTHER')],
      returned_edges: 1,
    };
    vi.spyOn(api, 'getCompanyGraph').mockImplementation((companyId, _params, signal) => {
      if (companyId === 'U_DEMO_001') {
        firstSignal = signal;
        return new Promise(() => {});
      }
      return Promise.resolve(second);
    });
    const router = renderAt(GRAPH);
    expect(screen.getByText('Загружаем финансовый граф…')).toBeInTheDocument();

    await act(() => router.navigate('/companies/U_SAME/graph'));
    expect(firstSignal?.aborted).toBe(true);
    expect(await screen.findByRole('heading', { name: 'Альфа-Эффект Домино: Вторая компания' })).toBeInTheDocument();
    expect(screen.queryByText(/Синтетическая компания 001/)).not.toBeInTheDocument();
  });

  it('reloads the graph for another demo role and resets the selection', async () => {
    setDemoActorId('demo_ceo');
    const spy = vi.spyOn(api, 'getCompanyGraph').mockResolvedValue(richGraph());
    renderAt(GRAPH);
    await screen.findByRole('table');
    selectEdge('Компания U_SAME → Синтетическая компания 001');
    expect(card()).toBeInTheDocument();

    fireEvent.change(screen.getByRole('combobox'), { target: { value: 'demo_cfo' } });
    await screen.findByRole('table');
    expect(spy).toHaveBeenCalledTimes(2);
    expect(screen.queryByRole('complementary', { name: 'Карточка на графе' })).not.toBeInTheDocument();
  });

  it('works end to end with the fixture transport for both demo roles', async () => {
    for (const actor of ['demo_ceo', 'demo_cfo']) {
      setDemoActorId(actor);
      const { unmount } = render(<RouterProvider router={createMemoryRouter(routes, { initialEntries: [GRAPH] })} />);
      expect(await screen.findByRole('table')).toBeInTheDocument();
      expect(screen.getByText(/Синтетический контрагент U_DEMO_PAYER → /)).toBeInTheDocument();
      unmount();
    }
  });
});
