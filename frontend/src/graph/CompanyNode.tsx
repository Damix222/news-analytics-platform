import { Handle, Position, type NodeProps } from '@xyflow/react';
import type { CSSProperties } from 'react';
import { Icon } from '../components/Icon';
import { formatRubCompact } from '../format';
import { counterpartiesLabel } from './GraphFlowHead';
import type { CompanyFlowNode, CompanyNodeData, Side } from './toFlow';

const SIDES: [Side, Position][] = [
  ['top', Position.Top],
  ['right', Position.Right],
  ['bottom', Position.Bottom],
  ['left', Position.Left],
];

/** Stagger of the falling tiles; the last ones never wait longer than this. */
const FALL_STEP_MS = 70;
const FALL_MAX_DELAY_MS = 1400;

/** Said by the side and the colour on screen; kept for screen readers. */
const ROLE_CAPTION = {
  payer: 'платит компании',
  recipient: 'получает от компании',
} as const;

/** Fall delay of a tile, shared by the canvas and the phone list. */
export function tileStyle({ order }: CompanyNodeData): CSSProperties {
  return { '--fall-delay': `${Math.min(order * FALL_STEP_MS, FALL_MAX_DELAY_MS)}ms` } as CSSProperties;
}

/** «−472,3 млн ₽»: a typographic minus for a negative balance. */
const signed = (amount: string) => formatRubCompact(amount).replace(/^-/, '\u2212');

/**
 * A company as a card of the payment flow. Counterparties: name, amount in the colour of the
 * side, rank inside the side. The selected company: what it received and paid over the links
 * on the scheme, which may be only part of its payments, so the balance says so.
 */
export function DominoTile({ data, selected }: { data: CompanyNodeData; selected: boolean }) {
  const { node, isCenter, role, paysCenter, getsFromCenter, partial, rank, balance, more } = data;
  const className = [
    'domino',
    `domino--${role}`,
    selected && 'domino--selected',
    !node.profile_available && 'domino--no-profile',
  ]
    .filter(Boolean)
    .join(' ');
  if (more) {
    const amount = more.side === 'left' ? paysCenter : getsFromCenter;
    return (
      <div className={`${className} domino--more`}>
        <span className="domino__icon" aria-hidden="true">
          <Icon name="counterparties" size={16} />
        </span>
        <span className="domino__body">
          <span className="domino__name">Ещё {counterpartiesLabel(more.count)}</span>
          <span className="domino__note">
            {partial ? 'сумма по показанным связям' : more.side === 'left' ? 'платят компании' : 'получают от компании'}
          </span>
          <span className="domino__money">
            <span className="domino__amount">{amount === null ? '—' : formatRubCompact(amount)}</span>
            <span className="domino__show">Показать</span>
          </span>
        </span>
        <span className="domino__more" aria-hidden="true">
          <Icon name="chevronDown" size={16} />
        </span>
      </div>
    );
  }
  if (isCenter) {
    return (
      <div className={className}>
        <div className="domino__head">
          <span className="domino__icon" aria-hidden="true">
            <Icon name="building" size={22} />
          </span>
          <span className="domino__title">
            <span className="domino__tag">Выбранная компания</span>
            <span className="domino__name">{node.display_name}</span>
          </span>
        </div>
        <dl className="domino__totals">
          <div className="domino__total">
            <dt>Получено</dt>
            <dd>{paysCenter === null ? '—' : formatRubCompact(paysCenter)}</dd>
          </div>
          <div className="domino__total">
            <dt>Отправлено</dt>
            <dd>{getsFromCenter === null ? '—' : formatRubCompact(getsFromCenter)}</dd>
          </div>
          {balance !== null && (
            <div className="domino__total domino__total--balance">
              <dt>
                Сальдо <span className="domino__qualifier">по показанным связям</span>
              </dt>
              <dd>{signed(balance)}</dd>
            </div>
          )}
        </dl>
        {partial && <span className="domino__footnote">Не все связи: суммы неполные</span>}
      </div>
    );
  }
  return (
    <div className={className}>
      <span className="domino__icon" aria-hidden="true">
        <Icon name="building" size={16} />
      </span>
      <span className="domino__body">
        <span className="domino__name">{node.display_name}</span>
        {!node.profile_available && <span className="domino__note">Профиль недоступен</span>}
        <span className="domino__money">
          {role === 'both' ? (
            <span className="domino__pair">
              <Flow label="платит" amount={paysCenter} direction="in" />
              <Flow label="получает" amount={getsFromCenter} direction="out" />
            </span>
          ) : role === 'payer' || role === 'recipient' ? (
            <span className="domino__amount">
              {formatRubCompact((role === 'payer' ? paysCenter : getsFromCenter)!)}
              <span className="visually-hidden"> {ROLE_CAPTION[role]}</span>
            </span>
          ) : (
            <span className="domino__caption">нет прямых платежей с компанией</span>
          )}
          {rank !== null && (
            <span className="domino__rank" title={`№${rank} по сумме на своей стороне схемы`}>
              №{rank}
            </span>
          )}
        </span>
      </span>
      <span className="domino__more" aria-hidden="true">
        <Icon name="chevronRight" size={16} />
      </span>
    </div>
  );
}

/** The tile on the React Flow canvas. Hidden handles let toFlow pick where each line attaches. */
export function CompanyNode({ data, selected }: NodeProps<CompanyFlowNode>) {
  // Handles live on the still slot: React Flow measures them, so they must not move with the fall.
  return (
    <div className={`domino-slot domino-slot--${data.role}`} style={tileStyle(data)} title={data.node.display_name}>
      {SIDES.map(([side, position]) => (
        <Handle
          key={`s-${side}`}
          id={`s-${side}`}
          type="source"
          position={position}
          isConnectable={false}
          className="graph-node__handle graph-node__handle--out"
        />
      ))}
      {SIDES.map(([side, position]) => (
        <Handle
          key={`t-${side}`}
          id={`t-${side}`}
          type="target"
          position={position}
          isConnectable={false}
          className="graph-node__handle graph-node__handle--in"
        />
      ))}
      {data.centerSlots && <CenterHandles slots={data.centerSlots} />}
      <DominoTile data={data} selected={selected} />
    </div>
  );
}

/** One attachment point per line on each side of the center, spread over its height. */
function CenterHandles({ slots }: { slots: { left: number; right: number } }) {
  const handles = (count: number, side: 'l' | 'r') =>
    Array.from({ length: count }, (_, index) => {
      const top = `${18 + (64 * (index + 0.5)) / count}%`;
      const position = side === 'l' ? Position.Left : Position.Right;
      return ['s', 't'].map((kind) => (
        <Handle
          key={`${kind}-${side}-${index}`}
          id={`${kind}-${side}-${index}`}
          type={kind === 's' ? 'source' : 'target'}
          position={position}
          isConnectable={false}
          className="graph-node__handle"
          style={{ top }}
        />
      ));
    });
  return (
    <>
      {handles(slots.left, 'l')}
      {handles(slots.right, 'r')}
    </>
  );
}

function Flow({ label, amount, direction }: { label: string; amount: string | null; direction: 'in' | 'out' }) {
  return (
    <span className={`domino__flow domino__flow--${direction}`}>
      <span className="domino__caption">{label}</span>{' '}
      <span className="domino__flow-amount">{amount === null ? '—' : formatRubCompact(amount)}</span>
    </span>
  );
}
