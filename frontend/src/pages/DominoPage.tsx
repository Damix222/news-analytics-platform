import {
  Background,
  Controls,
  MarkerType,
  ReactFlow,
  type EdgeTypes,
  type NodeTypes,
  type ReactFlowInstance,
} from '@xyflow/react';
import '@xyflow/react/dist/style.css';
import { useEffect, useMemo, useRef, useState, useSyncExternalStore, type RefObject } from 'react';
import { Link, useParams } from 'react-router-dom';
import { ApiError, api } from '../api';
import type { GraphResponse } from '../api/types';
import { Icon } from '../components/Icon';
import { EmptyState, ErrorState, LoadingState, describeError } from '../components/States';
import { config } from '../config';
import { formatRub } from '../format';
import { CompanyNode } from '../graph/CompanyNode';
import { GraphDetails, type GraphSelection } from '../graph/GraphDetails';
import { FlowEdge } from '../graph/FlowEdge';
import { GraphFlowHead } from '../graph/GraphFlowHead';
import { GraphSummary } from '../graph/GraphSummary';
import { DominoList } from '../graph/DominoList';
import {
  MORE_ID,
  isMoreId,
  toFlow,
  toFoldedFlow,
  type CompanyFlowNode,
  type FlowGraph,
  type LinkFlowEdge,
} from '../graph/toFlow';

/** Edge limits for «Показать больше»; the backend accepts 1..100. */
export const GRAPH_LIMITS = [10, 25, 50, 100] as const;

export const PAYMENTS_DISCLAIMER = 'Связи отражают наблюдаемые платежи, а не поставки, зависимость или ущерб.';
export const IMPACT_DISCLAIMER = 'Влияние событий на конкретных контрагентов не оценено.';

const nodeTypes: NodeTypes = { company: CompanyNode };
const edgeTypes: EdgeTypes = { flow: FlowEdge };

/** Money into the selected company is blue, money out of it is red, other links grey. */
const EDGE_COLORS = { in: '#2f6fe4', out: '#ef3124', side: '#9aa1ab' } as const;

/** «1 связь», «2 связи», «5 связей». */
export function linksLabel(count: number): string {
  const n = count % 100;
  const last = n % 10;
  const word = n > 10 && n < 20 ? 'связей' : last === 1 ? 'связь' : last >= 2 && last <= 4 ? 'связи' : 'связей';
  return `${count} ${word}`;
}

function describeGraphError(error: unknown) {
  if (error instanceof ApiError && error.status === 503) {
    return {
      title: 'Финансовые данные на сервере временно недоступны',
      hint: 'Каталог платежей на сервере не загружен или недоступен. Это не значит, что у компании нет связей.',
    };
  }
  if (error instanceof ApiError && error.status === 404) {
    return {
      title: 'Компания не найдена',
      hint: 'Такой компании нет в каталоге на сервере.',
    };
  }
  return describeError(error);
}

/** Альфа-Эффект Домино: observed payment links of one company (scope=company, no AI overlay). */
export function DominoPage() {
  const { companyId = '' } = useParams();
  // A new company starts from scratch: no stale graph, limit or selection.
  return <CompanyGraph key={companyId} companyId={companyId} />;
}

type GraphState =
  | { status: 'loading' }
  | { status: 'error'; error: unknown }
  | {
      status: 'ready';
      data: GraphResponse;
      more: 'idle' | 'loading' | { error: unknown };
    };

function CompanyGraph({ companyId }: { companyId: string }) {
  const [limitIndex, setLimitIndex] = useState(0);
  const [attempt, setAttempt] = useState(0);
  const [state, setState] = useState<GraphState>({ status: 'loading' });
  const [selection, setSelection] = useState<GraphSelection | null>(null);
  const limit = GRAPH_LIMITS[limitIndex]!;

  useEffect(() => {
    const controller = new AbortController();
    // A larger limit keeps the current graph on screen while the bigger one loads.
    setState((prev) => (prev.status === 'ready' ? { ...prev, more: 'loading' } : { status: 'loading' }));
    api.getCompanyGraph(companyId, { scope: 'company', limit }, controller.signal).then(
      (data) => !controller.signal.aborted && setState({ status: 'ready', data, more: 'idle' }),
      (error: unknown) =>
        !controller.signal.aborted &&
        setState((prev) => (prev.status === 'ready' ? { ...prev, more: { error } } : { status: 'error', error })),
    );
    return () => controller.abort();
  }, [companyId, limit, attempt]);

  useEffect(() => {
    if (!selection) return;
    const onKey = (event: KeyboardEvent) => event.key === 'Escape' && setSelection(null);
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, [selection]);

  const feedUrl = `/companies/${encodeURIComponent(companyId)}`;
  const retry = () => setAttempt((n) => n + 1);

  return (
    <section className="page">
      <Link to={feedUrl} className="back-link">
        <Icon name="arrowLeft" size={16} />К ленте компании
      </Link>
      <h1 className="page__title graph-title">
        <span className="graph-title__eyebrow">Альфа-Эффект Домино</span>
        {state.status === 'ready' && (
          <>
            <span className="visually-hidden">:</span> <span>{centerName(state.data)}</span>
          </>
        )}
      </h1>
      <p className="graph-disclaimer">
        <Icon name="info" size={16} />
        <span>
          <strong>{PAYMENTS_DISCLAIMER}</strong> {IMPACT_DISCLAIMER}
        </span>
      </p>
      {config.mode === 'fixtures' && (
        <p className="notice notice--strong" role="note">
          Синтетические данные: граф построен по вымышленным платежам из фикстур, backend не используется.
        </p>
      )}
      {state.status === 'loading' && <LoadingState label="Загружаем финансовый граф…" />}
      {state.status === 'error' && <ErrorState error={state.error} onRetry={retry} describe={describeGraphError} />}
      {state.status === 'ready' && (
        <GraphView
          data={state.data}
          limit={limit}
          more={state.more}
          selection={selection}
          onSelect={setSelection}
          onMore={() => setLimitIndex((i) => Math.min(i + 1, GRAPH_LIMITS.length - 1))}
          onRetryMore={retry}
        />
      )}
    </section>
  );
}

/** The card floats on the side opposite the selected tile (or the link's counterparty). */
function cardPlacement(flow: FlowGraph, selection: GraphSelection): 'left' | 'right' {
  const x = (id: string) => flow.nodes.find((n) => n.id === id)?.position.x ?? 0;
  if (selection.kind === 'more') return selection.side === 'right' ? 'left' : 'right';
  if (selection.kind === 'node') return x(selection.id) > 0 ? 'left' : 'right';
  const edge = flow.edges.find((e) => e.id === selection.id);
  if (!edge) return 'right';
  return x(edge.source) + x(edge.target) > 0 ? 'left' : 'right';
}

/** Stroke width of every payment line. */
const LINE_WIDTH = 2.5;
/** Space around the scheme inside the canvas. */
const CANVAS_PADDING = 24;
/** Below this scale the canvas text gets too small and the page shows the list instead. */
const MIN_READABLE_SCALE = 0.8;
/** The canvas never grows past this, so the selected company stays on the first screen. */
export const MAX_CANVAS_HEIGHT = 720;
const MAX_CANVAS_SHARE = 0.7;
/** How far a scheme may shrink by default; a long column (up to 100 tiles) shrinks further to fit. */
const MIN_ZOOM = 0.2;
/** Space kept around a bounded scheme, as a share of the canvas. */
const BOUNDED_PADDING = 0.04;

/** min(70vh, 720px), as in the stylesheet. */
function canvasLimit(): number {
  const viewport = typeof window.innerHeight === 'number' && window.innerHeight > 0 ? window.innerHeight : Infinity;
  return Math.min(MAX_CANVAS_HEIGHT, Math.round(viewport * MAX_CANVAS_SHARE));
}

/** Phones get the tiles as one column instead of the canvas. */
const NARROW_QUERY = '(max-width: 700px)';

function useElementWidth(ref: RefObject<HTMLElement | null>): number {
  const [width, setWidth] = useState(0);
  useEffect(() => {
    const element = ref.current;
    if (!element || typeof ResizeObserver !== 'function') return;
    const observer = new ResizeObserver(([entry]) => setWidth(Math.round(entry!.contentRect.width)));
    observer.observe(element);
    return () => observer.disconnect();
  }, [ref]);
  return width;
}

function useNarrowScreen(): boolean {
  return useSyncExternalStore(
    (onChange) => {
      const query = typeof window.matchMedia === 'function' ? window.matchMedia(NARROW_QUERY) : null;
      query?.addEventListener('change', onChange);
      return () => query?.removeEventListener('change', onChange);
    },
    () => typeof window.matchMedia === 'function' && window.matchMedia(NARROW_QUERY).matches,
  );
}

const centerName = (data: GraphResponse) =>
  data.nodes.find((n) => n.node_id === data.center_company_id)?.display_name ?? data.center_company_id;

interface GraphViewProps {
  data: GraphResponse;
  limit: number;
  more: 'idle' | 'loading' | { error: unknown };
  selection: GraphSelection | null;
  onSelect: (selection: GraphSelection | null) => void;
  onMore: () => void;
  onRetryMore: () => void;
}

function GraphView({ data, limit, more, selection, onSelect, onMore, onRetryMore }: GraphViewProps) {
  const stageRef = useRef<HTMLDivElement>(null);
  const phone = useNarrowScreen();
  // Every loaded link: totals, the summary, the phone list and the table.
  const full = useMemo(() => toFlow(data), [data]);
  // The canvas: long sides folded into «Ещё N»; the folded companies open as a list, not as tiles.
  const flow = useMemo(() => toFoldedFlow(data), [data]);
  const foldedOf = (side: 'left' | 'right') =>
    full.nodes.filter((n) => flow.hidden.get(n.id) === side).sort((a, b) => (a.data.rank ?? 0) - (b.data.rank ?? 0));
  // A small scheme is drawn at full size. A big one fits a canvas of bounded height and can be
  // dragged and zoomed; the selected company stays on the first screen.
  const [flowApi, setFlowApi] = useState<ReactFlowInstance<CompanyFlowNode, LinkFlowEdge> | null>(null);
  const width = useElementWidth(stageRef);
  const room = width - 2 * CANVAS_PADDING;
  const scale = width ? Math.min(1, room / flow.size.width) : 1;
  // Too small to read even at full width: the same tiles as one list instead.
  const narrow = phone || (width > 0 && room / flow.size.width < MIN_READABLE_SCALE);
  const fullHeight = Math.round(flow.size.height * scale + 2 * CANVAS_PADDING);
  const canvasHeight = Math.min(fullHeight, canvasLimit());
  const bounded = scale < 1 || fullHeight > canvasHeight;
  // A long column grows downwards; fitting it whole may need a zoom below the usual floor.
  const minZoom = Math.min(MIN_ZOOM, (canvasHeight * (1 - 2 * BOUNDED_PADDING)) / flow.size.height);
  const fitOptions = useMemo(
    () => ({ padding: bounded ? BOUNDED_PADDING : 0, maxZoom: 1, minZoom }),
    [bounded, minZoom],
  );
  useEffect(() => {
    if (!flowApi || !width) return;
    if (!flow.tall) {
      void flowApi.fitView(fitOptions);
      return;
    }
    // A long column opens at its top, full width and readable: the company and the largest
    // flows first. Drag to go down; the fit button shows the whole scheme.
    const zoom = Math.min(1, room / flow.size.width);
    void flowApi.setViewport({
      x: (width - flow.size.width * zoom) / 2 - flow.origin.x * zoom,
      y: CANVAS_PADDING - flow.origin.y * zoom,
      zoom,
    });
  }, [flowApi, width, room, flow, canvasHeight, fitOptions]);
  const nodesById = useMemo(() => new Map(data.nodes.map((n) => [n.node_id, n])), [data]);
  const drawnEdges = full.links;

  // A selection that is not on the current graph is ignored.
  const onGraph = (sel: GraphSelection) =>
    sel.kind === 'node'
      ? nodesById.has(sel.id)
      : sel.kind === 'edge'
        ? drawnEdges.some((e) => e.edge_id === sel.id)
        : [...flow.hidden.values()].includes(sel.side);
  const active = selection && onGraph(selection) ? selection : null;

  const nodes = useMemo(
    () =>
      flow.nodes.map((n) => ({
        ...n,
        selected:
          (active?.kind === 'node' && active.id === n.id) || (active?.kind === 'more' && n.id === MORE_ID[active.side]),
      })),
    [flow, active],
  );
  const edges = useMemo(
    () =>
      flow.edges.map((e): LinkFlowEdge => {
        const { direction } = e.data!;
        const selected = active?.kind === 'edge' && active.id === e.id;
        // With a company selected, its links stay bright and the rest step back.
        const related =
          (active?.kind === 'node' && (e.source === active.id || e.target === active.id)) ||
          (active?.kind === 'more' && e.id === MORE_ID[active.side]);
        const dimmed = active !== null && !selected && !related;
        return {
          ...e,
          selected,
          className: [
            'graph-edge',
            `graph-edge--${direction}`,
            selected && 'graph-edge--selected',
            related && 'graph-edge--related',
            dimmed && 'graph-edge--dimmed',
          ]
            .filter(Boolean)
            .join(' '),
          // One width for every line: the amount is on the tile, the line only shows the direction.
          style: { strokeWidth: LINE_WIDTH },
          markerEnd: {
            type: MarkerType.ArrowClosed,
            width: 18,
            height: 18,
            color: EDGE_COLORS[direction],
            markerUnits: 'userSpaceOnUse',
          },
        };
      }),
    [flow, active],
  );

  if (data.edges.length === 0) {
    return (
      <EmptyState
        title="Наблюдаемых платёжных связей для отображения нет"
        hint="В платёжных данных на сервере нет связей этой компании с другими компаниями. Это не оценка риска и не вывод о деятельности компании."
      />
    );
  }

  const canGrow = data.has_more && limit < GRAPH_LIMITS[GRAPH_LIMITS.length - 1]!;
  const name = (id: string) => nodesById.get(id)?.display_name ?? `Контрагент ${id}`;

  return (
    <>
      <p className="page__meta graph-meta">
        {data.has_more
          ? `Показаны ${linksLabel(data.returned_edges)} с наибольшей суммой платежей; у компании есть и другие наблюдаемые связи.`
          : `Показаны все наблюдаемые связи компании: ${linksLabel(data.returned_edges)}.`}{' '}
        {data.has_more && !canGrow && 'Интерфейс показывает не больше 100 связей. '}
        Подсветка по результатам AI-анализа на графе пока не подключена.
      </p>
      {flow.dropped.length > 0 && (
        <p className="notice" role="alert">
          Не показано связей: {flow.dropped.length}. Сервер не прислал данные об их участниках.
        </p>
      )}
      <GraphFlowHead nodes={full.nodes} partial={data.has_more} legend={!narrow} />
      <p className="graph-hint">
        {flow.tall && !narrow
          ? 'Схема длинная: перетащите её, чтобы пролистать, или нажмите рамку внизу, чтобы увидеть её целиком. '
          : ''}
        Нажмите на карточку, чтобы увидеть подробности
      </p>
      <div className="graph-stage" ref={stageRef}>
        {narrow ? (
          <DominoList nodes={full.nodes} selectedId={active?.kind === 'node' ? active.id : null} onSelect={onSelect} />
        ) : (
          <div
            className={`graph-canvas${bounded ? ' graph-canvas--bounded' : ''}`}
            aria-label="Схема финансовых связей"
            style={{ height: canvasHeight }}
          >
            <ReactFlow
              nodes={nodes}
              edges={edges}
              nodeTypes={nodeTypes}
              edgeTypes={edgeTypes}
              nodeOrigin={[0.5, 0.5]}
              onInit={setFlowApi}
              // A long column opens at its top instead (see the effect above).
              fitView={!flow.tall}
              fitViewOptions={fitOptions}
              minZoom={minZoom}
              maxZoom={1}
              // A small scheme is a still picture. A big one is dragged and zoomed by pinch or the
              // buttons; the mouse wheel always scrolls the page.
              panOnDrag={bounded}
              panOnScroll={false}
              zoomOnScroll={false}
              zoomOnPinch={bounded}
              zoomOnDoubleClick={false}
              preventScrolling={false}
              nodesDraggable={false}
              nodesConnectable={false}
              // «Ещё N» and its line open the list of the folded companies.
              onNodeClick={(_, node) =>
                onSelect(node.data.more ? { kind: 'more', side: node.data.more.side } : { kind: 'node', id: node.id })
              }
              onEdgeClick={(_, edge) =>
                onSelect(
                  isMoreId(edge.id)
                    ? { kind: 'more', side: edge.id === MORE_ID.left ? 'left' : 'right' }
                    : { kind: 'edge', id: edge.id },
                )
              }
              onPaneClick={() => onSelect(null)}
              proOptions={{ hideAttribution: true }}
            >
              <Background gap={28} size={1.2} color="#d8dce2" />
              {bounded && (
                // Under the selected company: the columns and their lines stay clear of the buttons.
                <Controls
                  showInteractive={false}
                  fitViewOptions={fitOptions}
                  position="bottom-center"
                  orientation="horizontal"
                />
              )}
            </ReactFlow>
          </div>
        )}
        {active && (
          <GraphDetails
            selection={active}
            nodes={nodesById}
            edges={drawnEdges}
            centerId={data.center_company_id}
            onSelect={onSelect}
            onClose={() => onSelect(null)}
            placement={cardPlacement(flow, active)}
            partial={data.has_more}
            folded={active.kind === 'more' ? foldedOf(active.side) : undefined}
          />
        )}
      </div>
      <GraphSummary nodes={full.nodes} partial={data.has_more} onSelect={onSelect} />

      {typeof more === 'object' && (
        <ErrorState error={more.error} onRetry={onRetryMore} describe={describeGraphError} />
      )}
      {canGrow && (
        <button
          type="button"
          className="button button--secondary load-more"
          onClick={onMore}
          disabled={more === 'loading'}
        >
          {more === 'loading' ? 'Загружаем…' : 'Показать больше'}
        </button>
      )}

      <table className="graph-table">
        <caption>Все связи списком</caption>
        <thead>
          <tr>
            <th scope="col">Отправитель → получатель</th>
            <th scope="col">Сумма платежей</th>
            <th scope="col">Операций</th>
            <th scope="col">Строк</th>
          </tr>
        </thead>
        <tbody>
          {drawnEdges.map((e) => (
            <tr
              key={e.edge_id}
              className={active?.kind === 'edge' && active.id === e.edge_id ? 'is-selected' : undefined}
            >
              <td>
                <button
                  type="button"
                  className="link-button"
                  onClick={() => {
                    onSelect({ kind: 'edge', id: e.edge_id });
                    // The card opens over the scheme, which may be scrolled out of view.
                    stageRef.current?.scrollIntoView?.({ behavior: 'smooth', block: 'center' });
                  }}
                >
                  {name(e.source_node_id)} → {name(e.target_node_id)}
                </button>
              </td>
              <td>{formatRub(e.pay_amount)}</td>
              <td>{e.pay_count}</td>
              <td>{e.record_count}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </>
  );
}
