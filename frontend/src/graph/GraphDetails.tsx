import type { ReactNode } from 'react';
import { Link } from 'react-router-dom';
import type { GraphEdge, GraphNode } from '../api/types';
import { CompanyAvatar } from '../components/CompanyAvatar';
import { formatRub, formatRubShort } from '../format';
import { counterpartiesLabel } from './GraphFlowHead';
import { sumDecimals, type CompanyFlowNode } from './toFlow';

/** Shown wherever totals are computed from a graph the backend cut by its limit. */
export const PARTIAL_SUMS_NOTE =
  'Показаны не все связи компании, поэтому суммы неполные: полный объём её платежей может быть больше.';

export type GraphSelection =
  | { kind: 'node'; id: string }
  | { kind: 'edge'; id: string }
  /** The «Ещё N» tile of a side: the counterparties folded into it. */
  | { kind: 'more'; side: 'left' | 'right' };

const companyUrl = (id: string) => `/companies/${encodeURIComponent(id)}`;

/** Meaning of is_intra_group: a GROUP_ID match only, never a transfer between own accounts. */
export function intraGroupText(value: boolean | null): string {
  if (value === true) return 'Обе компании из одной группы. Это не перевод между своими счетами';
  if (value === false) return 'Разные группы компаний';
  return 'Принадлежность к группе неизвестна';
}

interface DetailsProps {
  selection: GraphSelection;
  nodes: Map<string, GraphNode>;
  edges: GraphEdge[];
  centerId: string;
  onSelect: (selection: GraphSelection) => void;
  onClose: () => void;
  /** Which side of the canvas the card floats on: away from the selected tile. */
  placement?: 'left' | 'right';
  /** The backend has more links than shown: the center's sums are partial. */
  partial?: boolean;
  /** For a «more» selection: the folded counterparties of that side, largest first. */
  folded?: CompanyFlowNode[];
}

/** Side card for the selected company or payment link. Shows only what the backend sent. */
export function GraphDetails({
  selection,
  nodes,
  edges,
  centerId,
  onSelect,
  onClose,
  placement = 'right',
  partial = false,
  folded = [],
}: DetailsProps) {
  const name = (id: string) => nodes.get(id)?.display_name ?? `Контрагент ${id}`;

  let title: ReactNode;
  let body: ReactNode;
  if (selection.kind === 'more') {
    const pays = selection.side === 'left';
    title = (
      <div>
        <h2 className="graph-card__title">Ещё {counterpartiesLabel(folded.length)}</h2>
        <p className="graph-card__caption">
          {pays ? 'Платят компании' : 'Получают от компании'}
          {partial ? ', суммы по показанным связям' : ''}
        </p>
      </div>
    );
    body = (
      <>
        <ul className="graph-card__links-list graph-card__folded">
          {folded.map((n) => {
            const amount = pays ? n.data.paysCenter : n.data.getsFromCenter;
            return (
              <li key={n.id}>
                {n.data.rank !== null && <span className="graph-card__rank">№{n.data.rank}</span>}
                <NodeButton id={n.id} label={n.data.node.display_name} onSelect={onSelect} />
                <span className="muted" title={amount === null ? undefined : formatRub(amount)}>
                  {amount === null ? '—' : formatRubShort(amount)}
                </span>
              </li>
            );
          })}
        </ul>
        <p className="graph-card__caption">На схеме только крупнейшие потоки; все связи есть в таблице ниже.</p>
      </>
    );
  } else if (selection.kind === 'edge') {
    const edge = edges.find((e) => e.edge_id === selection.id)!;
    title = <h2 className="graph-card__title">Наблюдаемые платежи</h2>;
    body = (
      <>
        <p className="graph-card__amount">{formatRub(edge.pay_amount)}</p>
        <p className="graph-card__caption">сумма платежей в выгрузке кейса</p>
        <dl className="graph-card__route">
          <div>
            <dt>Кто платит</dt>
            <dd>
              <NodeButton id={edge.source_node_id} label={name(edge.source_node_id)} onSelect={onSelect} />
            </dd>
          </div>
          <div>
            <dt>Кто получает</dt>
            <dd>
              <NodeButton id={edge.target_node_id} label={name(edge.target_node_id)} onSelect={onSelect} />
            </dd>
          </div>
        </dl>
        <dl className="graph-card__facts">
          <div>
            <dt>Операций</dt>
            <dd>{edge.pay_count}</dd>
          </div>
          <div>
            <dt>Строк в выгрузке</dt>
            <dd>{edge.record_count}</dd>
          </div>
          <div className="graph-card__facts-wide">
            <dt>Группа</dt>
            <dd>{intraGroupText(edge.is_intra_group)}</dd>
          </div>
          <div className="graph-card__facts-wide">
            <dt>Источник</dt>
            <dd>платёжные данные кейса</dd>
          </div>
        </dl>
      </>
    );
  } else {
    const node = nodes.get(selection.id)!;
    const own = edges.filter((e) => e.source_node_id === node.node_id || e.target_node_id === node.node_id);
    const isCenter = node.node_id === centerId;
    const paid = sumDecimals(own.filter((e) => e.source_node_id === node.node_id).map((e) => e.pay_amount));
    const received = sumDecimals(own.filter((e) => e.target_node_id === node.node_id).map((e) => e.pay_amount));
    title = (
      <div className="graph-card__company">
        <CompanyAvatar name={node.display_name} id={node.company_id} />
        <div>
          <h2 className="graph-card__title">{node.display_name}</h2>
          <p className="graph-card__caption">
            {isCenter ? 'Выбранная компания' : roleText(node.node_id, own, centerId)}
          </p>
        </div>
      </div>
    );
    body = (
      <>
        <div className="graph-card__money">
          <div className="graph-card__money-item graph-card__money-item--in">
            <span>Получено по показанным связям</span>
            <strong title={received === null ? undefined : formatRub(received)}>
              {received === null ? '—' : formatRubShort(received)}
            </strong>
          </div>
          <div className="graph-card__money-item graph-card__money-item--out">
            <span>Заплачено по показанным связям</span>
            <strong title={paid === null ? undefined : formatRub(paid)}>
              {paid === null ? '—' : formatRubShort(paid)}
            </strong>
          </div>
        </div>
        {partial && isCenter && <p className="graph-card__partial">{PARTIAL_SUMS_NOTE}</p>}
        <dl className="graph-card__facts">
          <div className="graph-card__facts-wide">
            <dt>Группа компаний</dt>
            <dd>{node.group_id ?? 'группа неизвестна'}</dd>
          </div>
          <div className="graph-card__facts-wide">
            <dt>Профиль</dt>
            <dd>
              {!node.profile_available
                ? 'Подробный профиль контрагента недоступен'
                : isCenter
                  ? 'Выбранная компания'
                  : 'Профиль доступен'}
            </dd>
          </div>
          <div className="graph-card__facts-wide">
            <dt>ID в данных</dt>
            <dd className="graph-card__id">{node.company_id}</dd>
          </div>
        </dl>
        {node.profile_available && !isCenter && (
          <p className="graph-card__links">
            <Link to={companyUrl(node.company_id)}>Лента компании →</Link>
            <Link to={`${companyUrl(node.company_id)}/graph`}>Финансовые связи компании →</Link>
          </p>
        )}
        <h3 className="graph-card__subtitle">Связи на схеме</h3>
        {own.length === 0 ? (
          <p className="muted">На схеме нет связей с этой компанией.</p>
        ) : (
          <ul className="graph-card__links-list">
            {own.map((e) => (
              <li key={e.edge_id}>
                <button type="button" className="link-button" onClick={() => onSelect({ kind: 'edge', id: e.edge_id })}>
                  {name(e.source_node_id)} → {name(e.target_node_id)}
                </button>
                <span className="muted">{formatRub(e.pay_amount)}</span>
              </li>
            ))}
          </ul>
        )}
      </>
    );
  }

  return (
    <aside className={`graph-card graph-card--details graph-card--${placement}`} aria-label="Карточка на графе">
      <header className="graph-card__header">
        {title}
        <button type="button" className="drawer__close" onClick={onClose} aria-label="Закрыть карточку">
          ×
        </button>
      </header>
      {body}
    </aside>
  );
}

function roleText(id: string, own: GraphEdge[], centerId: string): string {
  const pays = own.some((e) => e.source_node_id === id && e.target_node_id === centerId);
  const gets = own.some((e) => e.source_node_id === centerId && e.target_node_id === id);
  if (pays && gets) return 'Платит компании и получает от неё';
  if (pays) return 'Платит компании';
  if (gets) return 'Получает от компании';
  return 'Нет прямых платежей с выбранной компанией';
}

function NodeButton({ id, label, onSelect }: { id: string; label: string; onSelect: DetailsProps['onSelect'] }) {
  return (
    <button type="button" className="link-button" onClick={() => onSelect({ kind: 'node', id })}>
      {label}
    </button>
  );
}
