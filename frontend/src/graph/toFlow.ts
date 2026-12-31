import type { Edge, Node } from '@xyflow/react';
import type { GraphEdge, GraphNode, GraphResponse } from '../api/types';

/** Where a counterparty sits relative to the center: who pays whom. */
export type NodeRole = 'center' | 'payer' | 'recipient' | 'both' | 'other';
/** Edge direction relative to the center; `side` links two counterparties. */
export type EdgeDirection = 'in' | 'out' | 'side';

export interface CompanyNodeData extends Record<string, unknown> {
  node: GraphNode;
  isCenter: boolean;
  role: NodeRole;
  /** Exact decimal sums on the drawn edges: this node → center and center → this node. For the center: totals. */
  paysCenter: string | null;
  getsFromCenter: string | null;
  /** 0..1, share of the largest flow on the graph (approximate, for size only). */
  weight: number;
  /** Position in the falling sequence: the center first, then by amount. */
  order: number;
  /** Center only: how many lines attach on its left and right side. */
  centerSlots: { left: number; right: number } | null;
  /** Center only: the backend has more links than shown, so its sums are partial. */
  partial: boolean;
  /** №1..N inside the node's column, by amount; null for the center and unlinked companies. */
  rank: number | null;
  /** Center only: received minus paid over the links shown (signed decimal), never the full balance. */
  balance: string | null;
  /** «Ещё N»: a folded tail of a side, standing for `count` loaded counterparties; null for real tiles. */
  more: { side: 'left' | 'right'; count: number } | null;
}
export type LinkEdgeData = {
  edge: GraphEdge;
  direction: EdgeDirection;
  weight: number;
  /** Which end of the line is the counterparty's tile: the amount pill sits next to it. */
  counterparty: 'source' | 'target' | null;
};
export type CompanyFlowNode = Node<CompanyNodeData, 'company'>;
export type LinkFlowEdge = Edge<LinkEdgeData>;

export type Side = 'top' | 'right' | 'bottom' | 'left';

export interface FlowGraph {
  nodes: CompanyFlowNode[];
  edges: LinkFlowEdge[];
  /** Edges whose payer or beneficiary is not among the nodes: not drawn, reported to the user. */
  dropped: GraphEdge[];
  /** Size of the drawing in layout pixels, so the canvas can fit it at full scale. */
  size: { width: number; height: number };
  /** Top left corner of the drawing in layout pixels. */
  origin: { x: number; y: number };
  /** A column longer than TALL_COLUMN: it grows downwards from the top of the drawing. */
  tall: boolean;
  /** Every real link drawn or folded into «Ещё N»: for the table and the details card. */
  links: GraphEdge[];
  /** Counterparties folded into «Ещё N», by side. */
  hidden: Map<string, 'left' | 'right'>;
}

/** Tiles a folded side keeps, largest first, as in the approved mock-up. */
export const VISIBLE_PER_SIDE = 7;
/** Ids of the «Ещё N» tiles and their lines; never sent by the backend. */
export const MORE_ID = { left: '__more_left', right: '__more_right' } as const;
export const isMoreId = (id: string) => id === MORE_ID.left || id === MORE_ID.right;

/** Distance from the center to the payer/beneficiary columns (tile centers). */
export const COLUMN_X = 450;
/** Vertical step inside a column: a counterparty tile plus a gap. */
export const ROW_GAP = 100;
/** Tile sizes; the canvas and the stylesheet (.flow-slot) share them. */
export const TILE_WIDTH = 228;
export const TILE_HEIGHT = 84;
export const CENTER_WIDTH = 256;
export const CENTER_HEIGHT = 228;
/** Companies without a direct link to the center: a row under the columns. */
const ROW_SIZE = 3;
const ROW_STEP = TILE_WIDTH + 32;
const ROW_MARGIN = 48;
/** Longer columns are not centered on the selected company but grow downwards from its top. */
export const TALL_COLUMN = 12;

const byId = (a: GraphNode, b: GraphNode) => (a.node_id < b.node_id ? -1 : a.node_id > b.node_id ? 1 : 0);
const spread = (index: number, count: number, step: number) => (index - (count - 1) / 2) * step;
const OPPOSITE: Record<Side, Side> = {
  top: 'bottom',
  bottom: 'top',
  left: 'right',
  right: 'left',
};

/** Fixed-point value of a non-negative decimal string, scaled by 10^scale. */
function toScaled(amount: string, scale: number): bigint | null {
  const match = /^(\d+)(?:\.(\d+))?$/.exec(amount);
  if (!match) return null;
  const fraction = (match[2] ?? '').padEnd(scale, '0').slice(0, scale);
  return BigInt(match[1]! + fraction);
}

/** Exact sum of decimal strings; null if any of them is not a plain non-negative decimal. */
export function sumDecimals(amounts: string[]): string | null {
  if (amounts.length === 0) return null;
  const scale = Math.max(...amounts.map((a) => a.split('.')[1]?.length ?? 0));
  let total = 0n;
  for (const a of amounts) {
    const value = toScaled(a, scale);
    if (value === null) return null;
    total += value;
  }
  if (scale === 0) return total.toString();
  const digits = total.toString().padStart(scale + 1, '0');
  return `${digits.slice(0, -scale)}.${digits.slice(-scale)}`;
}

/** Exact a − b of non-negative decimal strings, signed («-12.50»); null if either is not a plain decimal. */
export function subtractDecimals(a: string, b: string): string | null {
  const scale = Math.max(a.split('.')[1]?.length ?? 0, b.split('.')[1]?.length ?? 0);
  const x = toScaled(a, scale);
  const y = toScaled(b, scale);
  if (x === null || y === null) return null;
  const diff = x - y;
  const sign = diff < 0n ? '-' : '';
  const digits = (diff < 0n ? -diff : diff).toString().padStart(scale + 1, '0');
  return scale === 0 ? `${sign}${digits}` : `${sign}${digits.slice(0, -scale)}.${digits.slice(-scale)}`;
}

/** Larger-first comparison of decimal strings without floats; unparsable amounts go last. */
export function compareDecimalsDesc(a: string | null, b: string | null): number {
  const scale = Math.max(a?.split('.')[1]?.length ?? 0, b?.split('.')[1]?.length ?? 0);
  const x = a === null ? null : toScaled(a, scale);
  const y = b === null ? null : toScaled(b, scale);
  if (x === null || y === null) return x === null ? (y === null ? 0 : 1) : -1;
  return x > y ? -1 : x < y ? 1 : 0;
}

/** Approximate magnitude, only to size lines and bars; never shown as a number. */
export function approxAmount(amount: string | null): number {
  const value = amount === null ? NaN : Number.parseFloat(amount);
  return Number.isFinite(value) && value > 0 ? value : 0;
}

/**
 * GraphResponse → React Flow elements. Ids are kept as sent by the backend; an edge goes
 * from PAYER (source_node_id) to BENEFICIARY (target_node_id). The layout is deterministic, a
 * flow from left to right: counterparties that pay the center in one column on the left, those
 * that receive from it in one column on the right (two-way ones on the side of the larger flow),
 * ordered by amount, ties by id.
 * Node positions are centers (render with nodeOrigin [0.5, 0.5]).
 */
export function toFlow(graph: GraphResponse): FlowGraph {
  const center = graph.center_company_id;
  const known = new Set(graph.nodes.map((n) => n.node_id));
  const drawn = graph.edges.filter((e) => known.has(e.source_node_id) && known.has(e.target_node_id));
  const dropped = graph.edges.filter((e) => !drawn.includes(e));

  const toCenter = new Map<string, string[]>();
  const fromCenter = new Map<string, string[]>();
  const push = (map: Map<string, string[]>, id: string, amount: string) =>
    map.set(id, [...(map.get(id) ?? []), amount]);
  for (const e of drawn) {
    if (e.source_node_id === e.target_node_id) continue;
    if (e.target_node_id === center) push(toCenter, e.source_node_id, e.pay_amount);
    if (e.source_node_id === center) push(fromCenter, e.target_node_id, e.pay_amount);
  }
  const pays = (id: string) => sumDecimals(toCenter.get(id) ?? []);
  const gets = (id: string) => sumDecimals(fromCenter.get(id) ?? []);
  const total = (id: string) => sumDecimals([pays(id), gets(id)].filter((a): a is string => a !== null));
  // «Ещё N» always closes its column, whatever its sum.
  const byAmount = (amount: (id: string) => string | null) => (a: GraphNode, b: GraphNode) =>
    Number(isMoreId(a.node_id)) - Number(isMoreId(b.node_id)) ||
    compareDecimalsDesc(amount(a.node_id), amount(b.node_id)) ||
    byId(a, b);

  const others = graph.nodes.filter((n) => n.node_id !== center);
  const twoWay = others.filter((n) => toCenter.has(n.node_id) && fromCenter.has(n.node_id));
  // A two-way counterparty stands on the side of its larger flow; its tile shows both sums.
  const leansIn = (n: GraphNode) => compareDecimalsDesc(pays(n.node_id), gets(n.node_id)) <= 0;
  // Each side is ranked by its own direction only: what is paid to the center on the left,
  // what the center pays on the right, never a two-way turnover.
  const left = others
    .filter((n) => (toCenter.has(n.node_id) && !fromCenter.has(n.node_id)) || (twoWay.includes(n) && leansIn(n)))
    .sort(byAmount(pays));
  const right = others
    .filter((n) => (fromCenter.has(n.node_id) && !toCenter.has(n.node_id)) || (twoWay.includes(n) && !leansIn(n)))
    .sort(byAmount(gets));
  const unlinked = others.filter((n) => !toCenter.has(n.node_id) && !fromCenter.has(n.node_id)).sort(byId);

  // One column per side, largest amount on top. A short column is centered on the selected
  // company; a long one starts level with the top of the drawing (the short column or the
  // company, whichever is higher) and grows downwards, so the first screen shows the company and
  // the largest flows at a readable size. Lines never cross a tile: every tile of
  // a side stands in the same column, in the order of the line's point on the center.
  const positions = new Map<string, { x: number; y: number }>([[center, { x: 0, y: 0 }]]);
  const centeredTop = (count: number) => -((count - 1) / 2) * ROW_GAP;
  const tallTop = Math.min(
    -CENTER_HEIGHT / 2 + TILE_HEIGHT / 2,
    ...[left.length, right.length].filter((count) => count > 0 && count <= TALL_COLUMN).map(centeredTop),
  );
  const columnTop = (count: number) => (count > TALL_COLUMN ? tallTop : centeredTop(count));
  const column = (list: GraphNode[], direction: 1 | -1) =>
    list.forEach((n, i) =>
      positions.set(n.node_id, { x: direction * COLUMN_X, y: columnTop(list.length) + i * ROW_GAP }),
    );
  column(left, -1);
  column(right, 1);
  const columnYs = [...positions.values()].slice(1).map((p) => p.y);
  const top = Math.min(-CENTER_HEIGHT / 2, ...columnYs.map((y) => y - TILE_HEIGHT / 2));
  const bottom = Math.max(CENTER_HEIGHT / 2, ...columnYs.map((y) => y + TILE_HEIGHT / 2));
  const rowTop = bottom + ROW_MARGIN + TILE_HEIGHT / 2;
  unlinked.forEach((n, i) => {
    const line = Math.floor(i / ROW_SIZE);
    const count = Math.min(ROW_SIZE, unlinked.length - line * ROW_SIZE);
    positions.set(n.node_id, { x: spread(i % ROW_SIZE, count, ROW_STEP), y: rowTop + line * ROW_GAP });
  });
  const lowest = unlinked.length
    ? rowTop + (Math.ceil(unlinked.length / ROW_SIZE) - 1) * ROW_GAP + TILE_HEIGHT / 2
    : bottom;
  // Each side reaches the farther of its column and the row of unlinked tiles.
  const rowHalf = unlinked.length ? ((Math.min(ROW_SIZE, unlinked.length) - 1) / 2) * ROW_STEP + TILE_WIDTH / 2 : 0;
  const reach = (count: number) => Math.max(count ? COLUMN_X + TILE_WIDTH / 2 : 0, CENTER_WIDTH / 2, rowHalf);
  const size = {
    width: reach(left.length) + reach(right.length) + 2,
    height: lowest - top + 2,
  };
  const origin = { x: -reach(left.length) - 1, y: top - 1 };
  const tall = Math.max(left.length, right.length) > TALL_COLUMN;

  // Rank inside a side: №1 is the largest flow of that column.
  const rankOf = new Map<string, number>([
    ...left.map((n, i): [string, number] => [n.node_id, i + 1]),
    ...right.map((n, i): [string, number] => [n.node_id, i + 1]),
  ]);

  // Each line gets its own point on the center tile, in the order of the column, so lines never cross.
  const side = (id: string): 'left' | 'right' | null =>
    left.some((n) => n.node_id === id) ? 'left' : right.some((n) => n.node_id === id) ? 'right' : null;
  // Top to bottom; spaced by 2 to fit the payment-back offset below.
  const ranked = [...positions.entries()].sort(([, a], [, b]) => a.y - b.y || Math.abs(a.x) - Math.abs(b.x));
  const slotOrder = new Map(ranked.map(([id], i) => [id, i * 2]));
  const rank = (id: string) => slotOrder.get(id) ?? 0;
  const slots = new Map<string, { side: 'left' | 'right'; index: number }>();
  const centerSlots = { left: 0, right: 0 };
  for (const columnSide of ['left', 'right'] as const) {
    const own = drawn
      .filter((e) => {
        const other =
          e.source_node_id === center ? e.target_node_id : e.target_node_id === center ? e.source_node_id : null;
        return other !== null && other !== center && side(other) === columnSide;
      })
      .sort((a, b) => {
        const other = (e: GraphEdge) => (e.source_node_id === center ? e.target_node_id : e.source_node_id);
        // Within one counterparty its payment to the center comes first, matching its handles.
        const dir = (e: GraphEdge) => (e.target_node_id === center ? 0 : 1);
        return rank(other(a)) + dir(a) - (rank(other(b)) + dir(b)) || (a.edge_id < b.edge_id ? -1 : 1);
      });
    own.forEach((e, index) => slots.set(e.edge_id, { side: columnSide, index }));
    centerSlots[columnSide] = own.length;
  }

  // The chain falls from the center outwards: biggest payer, biggest recipient, next pair...
  const sequence = [center];
  for (let i = 0; i < Math.max(left.length, right.length); i++) {
    if (left[i]) sequence.push(left[i]!.node_id);
    if (right[i]) sequence.push(right[i]!.node_id);
  }
  sequence.push(...unlinked.map((n) => n.node_id));
  const order = new Map(sequence.map((id, i) => [id, i]));

  // «Ещё N» sums many links: it does not set the scale and its line is capped at the widest.
  const maxEdge = Math.max(...drawn.filter((e) => !isMoreId(e.edge_id)).map((e) => approxAmount(e.pay_amount)), 0);
  const weightOf = (amount: string | null) =>
    maxEdge > 0 ? Math.min(1, Math.sqrt(approxAmount(amount) / maxEdge)) : 0;
  const maxNode = Math.max(...others.map((n) => approxAmount(total(n.node_id))), 0);

  const nodes: CompanyFlowNode[] = graph.nodes.map((node) => {
    const id = node.node_id;
    const isCenter = id === center;
    const role: NodeRole = isCenter
      ? 'center'
      : toCenter.has(id) && fromCenter.has(id)
        ? 'both'
        : toCenter.has(id)
          ? 'payer'
          : fromCenter.has(id)
            ? 'recipient'
            : 'other';
    const received = isCenter ? sumDecimals([...toCenter.values()].flat()) : null;
    const paid = isCenter ? sumDecimals([...fromCenter.values()].flat()) : null;
    return {
      id,
      type: 'company',
      position: positions.get(id) ?? { x: 0, y: 0 },
      data: {
        node,
        isCenter,
        role,
        // For the center the two sums are its totals: received from and paid to counterparties.
        paysCenter: isCenter ? received : pays(id),
        getsFromCenter: isCenter ? paid : gets(id),
        weight: isCenter ? 1 : maxNode > 0 ? Math.sqrt(approxAmount(total(id)) / maxNode) : 0,
        order: order.get(id) ?? sequence.length,
        centerSlots: isCenter ? centerSlots : null,
        partial: isCenter && graph.has_more,
        rank: isMoreId(id) ? null : (rankOf.get(id) ?? null),
        // A side without links on the scheme counts as zero there: nothing was shown on it.
        balance: isCenter && (received ?? paid) !== null ? subtractDecimals(received ?? '0', paid ?? '0') : null,
        more: null,
      },
    };
  });

  const edges: LinkFlowEdge[] = drawn.map((edge) => {
    const direction: EdgeDirection =
      edge.target_node_id === center ? 'in' : edge.source_node_id === center ? 'out' : 'side';
    const slot = slots.get(edge.edge_id);
    let sourceHandle: string;
    let targetHandle: string;
    if (slot) {
      // Counterparties face the center: the left column with its right side and vice versa.
      const facing = slot.side === 'left' ? 'right' : 'left';
      const centerSide = slot.side === 'left' ? 'l' : 'r';
      sourceHandle = direction === 'in' ? `s-${facing}` : `s-${centerSide}-${slot.index}`;
      targetHandle = direction === 'in' ? `t-${centerSide}-${slot.index}` : `t-${facing}`;
    } else {
      const from = sideTowards(positions.get(edge.source_node_id)!, positions.get(edge.target_node_id)!);
      sourceHandle = `s-${from}`;
      targetHandle = `t-${OPPOSITE[from]}`;
    }
    return {
      id: edge.edge_id,
      type: 'flow',
      source: edge.source_node_id,
      target: edge.target_node_id,
      sourceHandle,
      targetHandle,
      data: {
        edge,
        direction,
        weight: weightOf(edge.pay_amount),
        counterparty: direction === 'in' ? 'source' : direction === 'out' ? 'target' : null,
      },
    };
  });

  return { nodes, edges, dropped, size, origin, tall, links: drawn, hidden: new Map() };
}

/**
 * The canvas layout with long sides folded: a side of more than VISIBLE_PER_SIDE + 1 tiles keeps
 * its largest VISIBLE_PER_SIDE and one «Ещё N» tile with the sum of the rest. The rest are never
 * drawn: dozens of lines into one tile read as a blot, so «Ещё N» opens them as a list instead.
 * Only loaded links are counted: with has_more the rest of the company's links are unknown, and
 * the tile says its sum covers the links shown. The center keeps its totals over all loaded
 * links; the table, the summary and the details card keep every link (see `links`).
 */
export function toFoldedFlow(graph: GraphResponse): FlowGraph {
  const full = toFlow(graph);
  const side = (where: 'left' | 'right') =>
    full.nodes
      .filter(
        (n) => !n.data.isCenter && n.data.role !== 'other' && (where === 'left' ? n.position.x < 0 : n.position.x > 0),
      )
      .sort((a, b) => a.position.y - b.position.y);
  const hidden = new Map<string, 'left' | 'right'>();
  const center = graph.center_company_id;
  const extraNodes: GraphNode[] = [];
  const extraEdges: GraphEdge[] = [];
  for (const where of ['left', 'right'] as const) {
    const list = side(where);
    if (list.length <= VISIBLE_PER_SIDE + 1) continue;
    const rest = list.slice(VISIBLE_PER_SIDE);
    rest.forEach((n) => hidden.set(n.id, where));
    // The flow of the side's direction only: what the rest pay the center, or receive from it.
    const restIds = new Set(rest.map((n) => n.id));
    const links = full.links.filter((e) =>
      where === 'left'
        ? e.target_node_id === center && restIds.has(e.source_node_id)
        : e.source_node_id === center && restIds.has(e.target_node_id),
    );
    const id = MORE_ID[where];
    extraNodes.push({
      node_id: id,
      company_id: id,
      display_name: `Ещё ${rest.length}`,
      profile_available: false,
      group_id: null,
      attention: 'not_assessed',
      reason_refs: [],
    });
    extraEdges.push({
      edge_id: id,
      source_node_id: where === 'left' ? id : center,
      target_node_id: where === 'left' ? center : id,
      pay_amount: sumDecimals(links.map((e) => e.pay_amount)) ?? '0',
      pay_count: links.reduce((n, e) => n + e.pay_count, 0),
      record_count: links.reduce((n, e) => n + e.record_count, 0),
      is_intra_group: null,
      source: links[0]?.source ?? 'payments_csv',
      reason_refs: [],
    });
  }
  if (!hidden.size) return full;

  const folded = toFlow({
    ...graph,
    nodes: [...graph.nodes.filter((n) => !hidden.has(n.node_id)), ...extraNodes],
    edges: [...full.links.filter((e) => !hidden.has(e.source_node_id) && !hidden.has(e.target_node_id)), ...extraEdges],
  });
  const fullCenter = full.nodes.find((n) => n.data.isCenter)!.data;
  const nodes = folded.nodes.map((n): CompanyFlowNode => {
    if (n.data.isCenter) {
      // The center's totals cover every loaded link, folded or not.
      const { paysCenter, getsFromCenter, balance } = fullCenter;
      return { ...n, data: { ...n.data, paysCenter, getsFromCenter, balance } };
    }
    if (!isMoreId(n.id)) return n;
    const where = n.id === MORE_ID.left ? 'left' : 'right';
    return {
      ...n,
      data: {
        ...n.data,
        partial: graph.has_more,
        more: { side: where, count: [...hidden.values()].filter((s) => s === where).length },
      },
    };
  });
  return { ...folded, nodes, dropped: full.dropped, links: full.links, hidden };
}

/** Side of `from` that faces `to`. */
export function sideTowards(from: { x: number; y: number }, to: { x: number; y: number }): Side {
  const dx = to.x - from.x;
  const dy = to.y - from.y;
  if (Math.abs(dx) >= Math.abs(dy)) return dx >= 0 ? 'right' : 'left';
  return dy >= 0 ? 'bottom' : 'top';
}
