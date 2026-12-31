import { Icon } from '../components/Icon';
import { formatRubCompact } from '../format';
import type { CompanyFlowNode } from './toFlow';

const lastDigits = (count: number) => ({ n: count % 100, last: count % 10 });

/** «1 контрагент», «3 контрагента», «12 контрагентов». */
export function counterpartiesLabel(count: number): string {
  const { n, last } = lastDigits(count);
  const word =
    n > 10 && n < 20
      ? 'контрагентов'
      : last === 1
        ? 'контрагент'
        : last >= 2 && last <= 4
          ? 'контрагента'
          : 'контрагентов';
  return `${count} ${word}`;
}

/** «от 1 контрагента», «от 9 контрагентов», «от 21 контрагента». */
export function fromCounterparties(count: number): string {
  const { n, last } = lastDigits(count);
  return `от ${count} ${last === 1 && n !== 11 ? 'контрагента' : 'контрагентов'}`;
}

/** «к 1 контрагенту», «к 9 контрагентам», «к 21 контрагенту». */
export function toCounterparties(count: number): string {
  const { n, last } = lastDigits(count);
  return `к ${count} ${last === 1 && n !== 11 ? 'контрагенту' : 'контрагентам'}`;
}

/**
 * Above the scheme: what came in and went out over the links shown, and from how many
 * counterparties on the scheme. Counts are the real tiles, two-way counterparties on both sides.
 */
export function GraphFlowHead({
  nodes,
  partial,
  legend,
}: {
  nodes: CompanyFlowNode[];
  /** has_more: the totals cover only the links the backend sent. */
  partial: boolean;
  /** The line legend makes sense only next to the canvas, not the phone list. */
  legend: boolean;
}) {
  const center = nodes.find((n) => n.data.isCenter);
  const others = nodes.filter((n) => !n.data.isCenter);
  const payers = others.filter((n) => n.data.paysCenter !== null).length;
  const recipients = others.filter((n) => n.data.getsFromCenter !== null).length;
  const received = center?.data.paysCenter ?? null;
  const paid = center?.data.getsFromCenter ?? null;
  const scope = partial ? <span className="graph-head__scope">по показанным связям</span> : null;

  return (
    <section className="graph-head" aria-label="Итоги по схеме">
      <div className="graph-head__total graph-head__total--in">
        <span className="graph-head__icon" aria-hidden="true">
          <Icon name="download" size={22} />
        </span>
        <span className="graph-head__text">
          <span className="graph-head__label">Входящие платежи {scope}</span>
          <span className="graph-head__amount">{received === null ? '—' : formatRubCompact(received)}</span>
          <span className="graph-head__count">
            {payers === 0 ? 'на схеме нет плательщиков' : fromCounterparties(payers)}
          </span>
        </span>
      </div>
      <div className="graph-head__total graph-head__total--out">
        <span className="graph-head__icon" aria-hidden="true">
          <Icon name="upload" size={22} />
        </span>
        <span className="graph-head__text">
          <span className="graph-head__label">Исходящие платежи {scope}</span>
          <span className="graph-head__amount">{paid === null ? '—' : formatRubCompact(paid)}</span>
          <span className="graph-head__count">
            {recipients === 0 ? 'на схеме нет получателей' : toCounterparties(recipients)}
          </span>
        </span>
      </div>
      {legend && (
        <div className="graph-head__legend">
          <span className="graph-head__legend-title">Потоки платежей</span>
          <ul aria-label="Обозначения">
            <li className="graph-head__line graph-head__line--in">
              <Arrow />
              Входящий платёж
            </li>
            <li className="graph-head__line graph-head__line--out">
              <Arrow />
              Исходящий платёж
            </li>
          </ul>
        </div>
      )}
    </section>
  );
}

function Arrow() {
  return (
    <svg width="30" height="10" viewBox="0 0 30 10" aria-hidden="true">
      <path d="M1 5h22" strokeWidth="2" strokeLinecap="round" />
      <path d="m21 1 8 4-8 4z" stroke="none" />
    </svg>
  );
}
