import { describe, expect, it } from 'vitest';
import graphResponse from '../../../data/fixtures/contracts/v0.2/graph-response.json';
import type { GraphEdge, GraphNode, GraphResponse } from '../api/types';
import {
  CENTER_HEIGHT,
  COLUMN_X,
  MORE_ID,
  VISIBLE_PER_SIDE,
  ROW_GAP,
  TALL_COLUMN,
  TILE_HEIGHT,
  compareDecimalsDesc,
  sideTowards,
  subtractDecimals,
  sumDecimals,
  toFlow,
  toFoldedFlow,
} from './toFlow';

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

const edge = (id: string, payer: string, beneficiary: string, amount = '100.00'): GraphEdge => ({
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

function graph(nodes: GraphNode[], edges: GraphEdge[]): GraphResponse {
  return {
    center_company_id: 'C',
    scope: 'company',
    group_id: null,
    nodes,
    edges,
    returned_edges: edges.length,
    has_more: false,
    analysis_id: null,
  };
}

const position = (flow: ReturnType<typeof toFlow>, id: string) => flow.nodes.find((n) => n.id === id)!.position;

describe('toFlow', () => {
  it('keeps backend ids and draws PAYER → BENEFICIARY', () => {
    const flow = toFlow(graphResponse as GraphResponse);
    expect(flow.nodes.map((n) => n.id)).toEqual(['U_DEMO_001', 'U_DEMO_MISSING']);
    expect(flow.edges).toHaveLength(1);
    const [e] = flow.edges;
    expect(e).toMatchObject({ id: 'edge_demo_001', source: 'U_DEMO_001', target: 'U_DEMO_MISSING' });
    expect(e!.data!.edge.pay_amount).toBe('999999999999999999999999999999.00000001');
    expect(flow.nodes[0]!.data.isCenter).toBe(true);
    expect(flow.nodes[1]!.data).toMatchObject({ isCenter: false, node: { profile_available: false } });
  });

  it('places payers left, beneficiaries right, two-way on the side of the larger flow', () => {
    const flow = toFlow(
      graph(
        [node('C'), node('P1'), node('P2'), node('B1'), node('T1'), node('T2'), node('X')],
        [
          edge('e1', 'P2', 'C'),
          edge('e2', 'P1', 'C'),
          edge('e3', 'C', 'B1'),
          edge('e4', 'T1', 'C', '500.00'),
          edge('e5', 'C', 'T1', '20.00'),
          edge('e6', 'T2', 'C', '10.00'),
          edge('e7', 'C', 'T2', '900.00'),
        ],
      ),
    );
    expect(position(flow, 'C')).toEqual({ x: 0, y: 0 });
    expect(position(flow, 'P1').x).toBe(-COLUMN_X);
    expect(position(flow, 'P2').x).toBe(-COLUMN_X);
    expect(position(flow, 'B1').x).toBe(COLUMN_X);
    expect(position(flow, 'T1').x).toBe(-COLUMN_X);
    expect(position(flow, 'T2').x).toBe(COLUMN_X);
    // Largest flow on top; equal amounts ordered by id.
    expect(position(flow, 'T1').y).toBeLessThan(position(flow, 'P1').y);
    expect(position(flow, 'P1').y).toBeLessThan(position(flow, 'P2').y);
    expect(position(flow, 'T2').y).toBeLessThan(position(flow, 'B1').y);
    // A node without a link to the center still gets a place (below).
    expect(position(flow, 'X').y).toBeGreaterThan(0);

    const e1 = flow.edges.find((e) => e.id === 'e1')!;
    expect(e1).toMatchObject({ sourceHandle: 's-right', data: { direction: 'in' } });
    expect(e1.targetHandle).toMatch(/^t-l-\d+$/);
    const e3 = flow.edges.find((e) => e.id === 'e3')!;
    expect(e3).toMatchObject({ source: 'C', target: 'B1', sourceHandle: 's-r-2', targetHandle: 't-left' });
    expect(e3.data!.direction).toBe('out');

    const data = (id: string) => flow.nodes.find((n) => n.id === id)!.data;
    expect(data('T1')).toMatchObject({ role: 'both', paysCenter: '500.00', getsFromCenter: '20.00' });
    expect(data('P1')).toMatchObject({ role: 'payer', paysCenter: '100.00', getsFromCenter: null });
    expect(data('X').role).toBe('other');
    // The center carries its totals: received and paid.
    expect(data('C')).toMatchObject({ role: 'center', paysCenter: '710.00', getsFromCenter: '1020.00', order: 0 });
    // The chain falls from the center outwards, biggest first.
    expect(data('T1').order).toBe(1);
    expect(data('T2').order).toBe(2);
  });

  it('gives every line its own point on the center, in column order, so lines never cross', () => {
    const flow = toFlow(
      graph(
        [node('C'), node('A'), node('B'), node('R')],
        [
          edge('a', 'A', 'C', '300.00'),
          edge('b', 'B', 'C', '200.00'),
          edge('back', 'C', 'B', '10.00'),
          edge('r', 'C', 'R'),
        ],
      ),
    );
    const handles = (id: string) => {
      const e = flow.edges.find((x) => x.id === id)!;
      return [e.sourceHandle, e.targetHandle];
    };
    // A (largest) on top, then B with its payment first and the center's payment back below it.
    expect(handles('a')).toEqual(['s-right', 't-l-0']);
    expect(handles('b')).toEqual(['s-right', 't-l-1']);
    expect(handles('back')).toEqual(['s-l-2', 't-right']);
    expect(handles('r')).toEqual(['s-r-0', 't-left']);
    expect(flow.nodes.find((n) => n.id === 'C')!.data.centerSlots).toEqual({ left: 3, right: 1 });
  });

  it('ranks each side by amount and keeps the balance only over the links shown', () => {
    const flow = toFlow(
      graph(
        [node('C'), node('P1'), node('P2'), node('R1'), node('R2'), node('X')],
        [
          edge('p1', 'P1', 'C', '50.00'),
          edge('p2', 'P2', 'C', '70.25'),
          edge('r1', 'C', 'R1', '300.00'),
          edge('r2', 'C', 'R2', '10.00'),
        ],
      ),
    );
    const data = (id: string) => flow.nodes.find((n) => n.id === id)!.data;
    expect([data('P2').rank, data('P1').rank, data('R1').rank, data('R2').rank]).toEqual([1, 2, 1, 2]);
    expect(data('C').rank).toBeNull();
    expect(data('X').rank).toBeNull();
    // 120.25 received − 310.00 paid, exact decimals.
    expect(data('C').balance).toBe('-189.75');
    expect(data('P1').balance).toBeNull();
    // The amount pill stands next to the counterparty: the payer for money in, the recipient for money out.
    const end = (id: string) => flow.edges.find((e) => e.id === id)!.data!.counterparty;
    expect([end('p1'), end('r1')]).toEqual(['source', 'target']);
    expect(flow.edges.every((e) => e.type === 'flow')).toBe(true);
  });

  it('ranks a two-way counterparty by the flow of its side, not by its turnover', () => {
    // B pays 10 and gets 9 back: it stands with the payers, below A, which pays 15.
    const flow = toFlow(
      graph(
        [node('C'), node('A'), node('B'), node('R'), node('S')],
        [
          edge('a', 'A', 'C', '15.00'),
          edge('b-in', 'B', 'C', '10.00'),
          edge('b-out', 'C', 'B', '9.00'),
          // S gets 20 and pays 19 back: with the recipients, below R, which gets 25.
          edge('r', 'C', 'R', '25.00'),
          edge('s-out', 'C', 'S', '20.00'),
          edge('s-in', 'S', 'C', '19.00'),
        ],
      ),
    );
    const data = (id: string) => flow.nodes.find((n) => n.id === id)!.data;
    expect([data('A').rank, data('B').rank]).toEqual([1, 2]);
    expect(position(flow, 'A').y).toBeLessThan(position(flow, 'B').y);
    expect(position(flow, 'B').x).toBe(-COLUMN_X);
    expect([data('R').rank, data('S').rank]).toEqual([1, 2]);
    expect(position(flow, 'R').y).toBeLessThan(position(flow, 'S').y);
    expect(position(flow, 'S').x).toBe(COLUMN_X);
  });

  it('counts a side without links on the scheme as zero in the balance', () => {
    const flow = toFlow(graph([node('C'), node('R')], [edge('r', 'C', 'R', '5.5')]));
    expect(flow.nodes.find((n) => n.id === 'C')!.data.balance).toBe('-5.5');
    expect(toFlow(graph([node('C')], [])).nodes[0]!.data.balance).toBeNull();
  });

  it('reports partial sums on the center when the backend cut the graph', () => {
    const cut = { ...graph([node('C'), node('A')], [edge('a', 'A', 'C')]), has_more: true };
    expect(toFlow(cut).nodes.find((n) => n.id === 'C')!.data.partial).toBe(true);
    expect(toFlow({ ...cut, has_more: false }).nodes.find((n) => n.id === 'C')!.data.partial).toBe(false);
  });

  it('scales lines by amount without parsing amounts for display', () => {
    const flow = toFlow(
      graph([node('C'), node('A'), node('B')], [edge('big', 'A', 'C', '400.00'), edge('small', 'C', 'B', '100.00')]),
    );
    const weight = (id: string) => flow.edges.find((e) => e.id === id)!.data!.weight;
    expect(weight('big')).toBe(1);
    expect(weight('small')).toBeCloseTo(0.5);
  });

  it('is deterministic regardless of input order', () => {
    const nodes = [node('C'), node('A'), node('B'), node('D')];
    const edges = [edge('e1', 'A', 'C'), edge('e2', 'C', 'B'), edge('e3', 'D', 'C'), edge('e4', 'C', 'D')];
    const first = toFlow(graph(nodes, edges));
    const second = toFlow(graph([...nodes].reverse(), [...edges].reverse()));
    for (const n of first.nodes) expect(position(second, n.id)).toEqual(n.position);
    expect(toFlow(graph(nodes, edges))).toEqual(first);
  });

  it('does not draw an edge to a missing node and reports it', () => {
    const flow = toFlow(graph([node('C'), node('A')], [edge('ok', 'A', 'C'), edge('lost', 'C', 'GHOST')]));
    expect(flow.edges.map((e) => e.id)).toEqual(['ok']);
    expect(flow.dropped.map((e) => e.edge_id)).toEqual(['lost']);
    expect(flow.nodes.map((n) => n.id)).not.toContain('GHOST');
  });

  it('picks the side facing the other node', () => {
    expect(sideTowards({ x: 0, y: 0 }, { x: 10, y: 1 })).toBe('right');
    expect(sideTowards({ x: 0, y: 0 }, { x: -10, y: 1 })).toBe('left');
    expect(sideTowards({ x: 0, y: 0 }, { x: 1, y: 10 })).toBe('bottom');
    expect(sideTowards({ x: 0, y: 0 }, { x: 1, y: -10 })).toBe('top');
  });
});

describe('toFlow with many links', () => {
  const payersGraph = (count: number) => {
    const payers = Array.from({ length: count }, (_, i) => `P${String(i).padStart(2, '0')}`);
    // Larger amounts for smaller indexes, so the order is P00, P01, ...
    const flow = toFlow(
      graph(
        [node('C'), ...payers.map((id) => node(id))],
        payers.map((id, i) => edge(`e${id}`, id, 'C', `${1000 - i}.00`)),
      ),
    );
    return { payers, flow };
  };

  /** Top and bottom edges of a tile by its center, for overlap checks. */
  const span = (flow: ReturnType<typeof toFlow>, id: string) => {
    const { y } = position(flow, id);
    const half = (id === 'C' ? CENTER_HEIGHT : TILE_HEIGHT) / 2;
    return [y - half, y + half] as const;
  };

  it.each([1, 4, TALL_COLUMN, TALL_COLUMN + 1, 50, 100])(
    'keeps %i payers in one column, largest on top, without overlaps',
    (count) => {
      const { payers, flow } = payersGraph(count);
      expect(new Set(payers.map((id) => position(flow, id).x))).toEqual(new Set([-COLUMN_X]));
      const ys = payers.map((id) => position(flow, id).y);
      // P00 has the largest amount: strictly falling amounts go strictly down.
      for (let i = 1; i < ys.length; i++) expect(ys[i]! - ys[i - 1]!).toBe(ROW_GAP);
      // Tiles of a column never overlap: the step is larger than a tile.
      for (let i = 1; i < payers.length; i++) {
        expect(span(flow, payers[i]!)[0]).toBeGreaterThan(span(flow, payers[i - 1]!)[1]);
      }
      expect(payers.map((id) => flow.nodes.find((n) => n.id === id)!.data.rank)).toEqual(payers.map((_, i) => i + 1));
      // The drawing covers every tile.
      const tops = flow.nodes.map((n) => span(flow, n.id)[0]);
      const bottoms = flow.nodes.map((n) => span(flow, n.id)[1]);
      expect(flow.origin.y).toBeLessThanOrEqual(Math.min(...tops));
      expect(flow.origin.y + flow.size.height).toBeGreaterThanOrEqual(Math.max(...bottoms));
    },
  );

  it('centers a short column on the selected company', () => {
    const { payers, flow } = payersGraph(5);
    const ys = payers.map((id) => position(flow, id).y);
    expect(ys[0]! + ys.at(-1)!).toBe(0);
    expect(flow.tall).toBe(false);
  });

  it('grows a long column downwards from the top of the selected company', () => {
    const { payers, flow } = payersGraph(TALL_COLUMN + 1);
    expect(flow.tall).toBe(true);
    expect(span(flow, payers[0]!)[0]).toBe(span(flow, 'C')[0]);
    expect(flow.origin.y).toBe(-CENTER_HEIGHT / 2 - 1);
    // 100 tiles make a long strip, not a wrapped grid.
    const big = payersGraph(100).flow;
    expect(big.size.height).toBeGreaterThan(99 * ROW_GAP);
    expect(big.size.width).toBe(payersGraph(1).flow.size.width);
  });

  it('keeps a separate point on the center for every link of a long side', () => {
    const { flow } = payersGraph(30);
    const handles = flow.edges.map((e) => e.targetHandle);
    expect(new Set(handles).size).toBe(30);
    expect(flow.nodes.find((n) => n.id === 'C')!.data.centerSlots).toEqual({ left: 30, right: 0 });
  });
});

describe('toFoldedFlow', () => {
  /** `payers` pay the center 1000, 999, ...; `recipients` get 2000, 1999, ... */
  const sides = (payers: number, recipients: number, hasMore = false) => {
    const p = Array.from({ length: payers }, (_, i) => `P${String(i).padStart(2, '0')}`);
    const r = Array.from({ length: recipients }, (_, i) => `R${String(i).padStart(2, '0')}`);
    return {
      ...graph(
        [node('C'), ...p.map((id) => node(id)), ...r.map((id) => node(id))],
        [
          ...p.map((id, i) => edge(`e${id}`, id, 'C', `${1000 - i}.00`)),
          ...r.map((id, i) => edge(`e${id}`, 'C', id, `${2000 - i}.00`)),
        ],
      ),
      has_more: hasMore,
    };
  };
  it('keeps short sides as they are, never folding a single tile', () => {
    const data = sides(3, VISIBLE_PER_SIDE + 1);
    expect(toFoldedFlow(data)).toEqual(toFlow(data));
  });

  it('folds the tail of a long side into «Ещё N» with the exact sum of the loaded links', () => {
    const data = sides(2, 10, true);
    const flow = toFoldedFlow(data);
    const ids = flow.nodes.filter((n) => n.position.x > 0).sort((a, b) => a.position.y - b.position.y);
    // The 7 largest, then «Ещё 3» closing the column.
    expect(ids.map((n) => n.id)).toEqual(['R00', 'R01', 'R02', 'R03', 'R04', 'R05', 'R06', MORE_ID.right]);
    const more = ids.at(-1)!.data;
    expect(more.more).toEqual({ side: 'right', count: 3 });
    expect(more.rank).toBeNull();
    expect(more.partial).toBe(true);
    // 1993 + 1992 + 1991, only links that were loaded.
    expect(more.getsFromCenter).toBe('5976.00');
    const line = flow.edges.find((e) => e.id === MORE_ID.right)!;
    expect(line).toMatchObject({ source: 'C', target: MORE_ID.right });
    expect(line.data!.weight).toBeLessThanOrEqual(1);
    expect([...flow.hidden.keys()]).toEqual(['R07', 'R08', 'R09']);
    // The center keeps its totals over every loaded link; the table keeps every link.
    const center = flow.nodes.find((n) => n.data.isCenter)!.data;
    expect(center).toMatchObject({
      paysCenter: '1999.00',
      getsFromCenter: sumDecimals(data.edges.slice(2).map((e) => e.pay_amount)),
    });
    expect(flow.links).toHaveLength(12);
    // The left side has 2 tiles: untouched.
    expect(
      flow.nodes
        .filter((n) => n.position.x < 0)
        .map((n) => n.id)
        .sort(),
    ).toEqual(['P00', 'P01']);
  });

  it('folds each side on its own and never draws the rest as tiles', () => {
    const data = sides(20, 30);
    const flow = toFoldedFlow(data);
    expect(flow.nodes).toHaveLength(1 + 2 * (VISIBLE_PER_SIDE + 1));
    expect(flow.tall).toBe(false);
    const hidden = [...flow.hidden.values()];
    expect(hidden.filter((s) => s === 'left')).toHaveLength(20 - VISIBLE_PER_SIDE);
    expect(hidden.filter((s) => s === 'right')).toHaveLength(30 - VISIBLE_PER_SIDE);
  });

  it('folds a two-way counterparty by the flow of its side', () => {
    const data = sides(0, 9);
    // R08 is last on the right by what it gets, whatever it pays back.
    data.edges.push(edge('back', 'R08', 'C', '1.00'));
    const flow = toFoldedFlow(data);
    expect(flow.hidden).toEqual(
      new Map([
        ['R07', 'right'],
        ['R08', 'right'],
      ]),
    );
    expect(flow.nodes.find((n) => n.id === MORE_ID.right)!.data.getsFromCenter).toBe('3985.00');
  });
});

describe('decimal helpers', () => {
  it('sums decimal strings exactly', () => {
    expect(sumDecimals(['999999999999999999999999999999.00000001', '0.99999999'])).toBe(
      '1000000000000000000000000000000.00000000',
    );
    expect(sumDecimals(['1.5', '2'])).toBe('3.5');
    expect(sumDecimals([])).toBeNull();
    expect(sumDecimals(['1', 'abc'])).toBeNull();
  });

  it('subtracts decimal strings exactly, with a sign', () => {
    expect(subtractDecimals('169.6', '641.95')).toBe('-472.35');
    expect(subtractDecimals('10', '3')).toBe('7');
    expect(subtractDecimals('0.10', '0.1')).toBe('0.00');
    expect(subtractDecimals('1', 'x')).toBeNull();
  });

  it('orders larger amounts first', () => {
    expect(compareDecimalsDesc('10.5', '9.99')).toBeLessThan(0);
    expect(compareDecimalsDesc('1.10', '1.1')).toBe(0);
    expect(compareDecimalsDesc(null, '1')).toBeGreaterThan(0);
  });
});
