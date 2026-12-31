import { fireEvent, render, screen, within } from '@testing-library/react';
import type { ReactNode } from 'react';
import { RouterProvider, createMemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import graphResponse from '../../../data/fixtures/contracts/v0.2/graph-response.json';
import { api } from '../api';
import type { GraphEdge, GraphNode, GraphResponse } from '../api/types';
import { setDemoActorId } from '../demoActor';

vi.mock('../config', () => ({
  config: { apiBaseUrl: '', mode: 'fixtures', demoActorId: null },
  readConfig: vi.fn(),
}));

// React Flow has no layout in jsdom: a stand-in canvas that reports its props and fitView calls.
const fitView = vi.fn(() => Promise.resolve(true));
const setViewport = vi.fn((_viewport: { x: number; y: number; zoom: number }) => Promise.resolve(true));
vi.mock('@xyflow/react', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@xyflow/react')>();
  const { useEffect } = await import('react');
  return {
    ...actual,
    ReactFlow: (props: {
      nodes: { id: string }[];
      onNodeClick?: (event: unknown, node: unknown) => void;
      panOnDrag?: boolean;
      fitView?: boolean;
      zoomOnPinch?: boolean;
      onInit?: (instance: unknown) => void;
      children?: ReactNode;
    }) => {
      const { onInit } = props;
      useEffect(() => onInit?.({ fitView, setViewport }), [onInit]);
      return (
        <div
          data-testid="flow"
          data-nodes={props.nodes.length}
          data-pan={String(props.panOnDrag)}
          data-fit={String(props.fitView)}
          data-pinch={String(props.zoomOnPinch)}
        >
          {/* Each node as a plain button, so a test can click a tile. */}
          {props.nodes.map((n) => (
            <button key={n.id} type="button" data-testid={`node-${n.id}`} onClick={(e) => props.onNodeClick?.(e, n)} />
          ))}
          {props.children}
        </div>
      );
    },
    Background: () => null,
    Controls: () => <div data-testid="controls" />,
  };
});

const { routes } = await import('../routes');
const { DominoList } = await import('../graph/DominoList');
const { toFlow } = await import('../graph/toFlow');
const { MAX_CANVAS_HEIGHT } = await import('./DominoPage');

const STAGE_WIDTH = 1200;

beforeEach(() => {
  // The stage reports a desktop width, so the canvas (not the phone list) is shown and fitted.
  globalThis.ResizeObserver = class {
    constructor(private callback: ResizeObserverCallback) {}
    observe() {
      this.callback([{ contentRect: { width: STAGE_WIDTH } } as ResizeObserverEntry], this as never);
    }
    unobserve() {}
    disconnect() {}
  } as unknown as typeof ResizeObserver;
});

afterEach(() => {
  vi.restoreAllMocks();
  fitView.mockClear();
  setViewport.mockClear();
  window.sessionStorage.clear();
});

const node = (id: string): GraphNode => ({
  node_id: id,
  company_id: id,
  display_name: `Компания ${id}`,
  profile_available: false,
  group_id: null,
  attention: 'not_assessed',
  reason_refs: [],
});

const edge = (id: string, payer: string, beneficiary: string, amount: string): GraphEdge => ({
  edge_id: id,
  source_node_id: payer,
  target_node_id: beneficiary,
  pay_amount: amount,
  pay_count: 1,
  record_count: 1,
  is_intra_group: null,
  source: 'payments_csv',
  reason_refs: [],
});

/** Center U_DEMO_001 with `count` links: every third pays the center, the rest receive from it. */
function graphWith(count: number, hasMore: boolean): GraphResponse {
  const others = Array.from({ length: count }, (_, i) => `U_${String(i).padStart(3, '0')}`);
  return {
    ...(structuredClone(graphResponse) as GraphResponse),
    nodes: [node('U_DEMO_001'), ...others.map(node)],
    edges: others.map((id, i) =>
      i % 3 === 0
        ? edge(`e${i}`, id, 'U_DEMO_001', `${(count - i) * 1000000}.0`)
        : edge(`e${i}`, 'U_DEMO_001', id, `${(count - i) * 1000000}.0`),
    ),
    returned_edges: count,
    has_more: hasMore,
  };
}

const canvas = () => screen.getByLabelText('Схема финансовых связей');
const canvasHeight = () => Number.parseInt(canvas().style.height, 10);

function renderGraph() {
  const router = createMemoryRouter(routes, { initialEntries: ['/companies/U_DEMO_001/graph'] });
  render(<RouterProvider router={router} />);
}

describe('graph canvas size', () => {
  it('keeps a small scheme at full size, as a still picture', async () => {
    setDemoActorId('demo_ceo');
    vi.spyOn(api, 'getCompanyGraph').mockResolvedValue(graphWith(2, false));
    renderGraph();

    await screen.findByTestId('flow');
    expect(canvas()).not.toHaveClass('graph-canvas--bounded');
    expect(canvasHeight()).toBeLessThan(MAX_CANVAS_HEIGHT);
    expect(screen.getByTestId('flow')).toHaveAttribute('data-pan', 'false');
    expect(screen.queryByTestId('controls')).not.toBeInTheDocument();
  });

  it('bounds the canvas, folds long sides into «Ещё N» and lists them on click', async () => {
    setDemoActorId('demo_ceo');
    const spy = vi
      .spyOn(api, 'getCompanyGraph')
      .mockImplementation(async (_id, params) => graphWith(params?.limit ?? 10, (params?.limit ?? 10) < 100));
    renderGraph();

    expect(await screen.findByTestId('flow')).toHaveAttribute('data-nodes', '11');
    expect(canvas()).toHaveClass('graph-canvas', 'graph-canvas--bounded');
    expect(canvasHeight()).toBeLessThanOrEqual(Math.min(MAX_CANVAS_HEIGHT, Math.round(window.innerHeight * 0.7)));
    // Ten links: short columns, the whole scheme is fitted.
    await vi.waitFor(() => expect(fitView).toHaveBeenCalled());
    expect(setViewport).not.toHaveBeenCalled();
    expect(screen.getByTestId('flow')).toHaveAttribute('data-fit', 'true');
    // A big scheme can be dragged and zoomed.
    expect(screen.getByTestId('flow')).toHaveAttribute('data-pan', 'true');
    expect(screen.getByTestId('flow')).toHaveAttribute('data-pinch', 'true');
    expect(screen.getByTestId('controls')).toBeInTheDocument();

    for (const limit of [25, 50, 100]) {
      const calls = fitView.mock.calls.length;
      fireEvent.click(screen.getByRole('button', { name: 'Показать больше' }));
      await vi.waitFor(() => expect(spy.mock.calls.at(-1)![1]).toEqual({ scope: 'company', limit }));
      // Long sides fold to 7 tiles and «Ещё N»: the center and both columns, fitted again.
      await vi.waitFor(() => expect(screen.getByTestId('flow')).toHaveAttribute('data-nodes', String(1 + 2 * 8)));
      await vi.waitFor(() => expect(fitView.mock.calls.length).toBeGreaterThan(calls));
      expect(canvasHeight()).toBeLessThanOrEqual(MAX_CANVAS_HEIGHT);
    }
    // The table keeps every link, folded or not.
    expect(within(screen.getByRole('table')).getAllByRole('row')).toHaveLength(101);

    // «Ещё N» opens the folded companies as a list, never as more tiles and lines.
    fireEvent.click(screen.getByTestId('node-__more_right'));
    const card = await screen.findByRole('complementary', { name: 'Карточка на графе' });
    expect(within(card).getByRole('heading', { name: 'Ещё 59 контрагентов' })).toBeInTheDocument();
    expect(within(card).getAllByRole('listitem')).toHaveLength(59);
    expect(screen.getByTestId('flow')).toHaveAttribute('data-nodes', String(1 + 2 * 8));
    expect(setViewport).not.toHaveBeenCalled();
    // One of them opens its own card.
    fireEvent.click(within(card).getAllByRole('listitem')[0]!.querySelector('button')!);
    await vi.waitFor(() =>
      expect(
        within(screen.getByRole('complementary', { name: 'Карточка на графе' })).getByText('Получает от компании'),
      ).toBeInTheDocument(),
    );
    // The links table stays under the scheme.
    expect(screen.getByRole('table')).toBeInTheDocument();
  });
});

describe('phone list of a long scheme', () => {
  it('reads by amount, top to bottom', () => {
    const data = graphWith(60, false);
    const flow = toFlow(data);
    // One column per side on the canvas, however long.
    expect(new Set(flow.nodes.filter((n) => n.position.x > 0).map((n) => n.position.x)).size).toBe(1);
    render(<DominoList nodes={flow.nodes} selectedId={null} onSelect={() => {}} />);
    const ids = [...document.querySelectorAll('.domino-list__group--out .domino-button')].map((b) =>
      b.getAttribute('data-id'),
    );
    // Recipients are every index not divisible by 3, with amounts falling by index.
    const expected = data.nodes
      .slice(1)
      .filter((_, i) => i % 3 !== 0)
      .map((n) => n.node_id);
    expect(ids).toEqual(expected);
  });
});
