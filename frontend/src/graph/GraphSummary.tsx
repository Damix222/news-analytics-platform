import { formatRubShort } from '../format';
import { PARTIAL_SUMS_NOTE, type GraphSelection } from './GraphDetails';
import { approxAmount, compareDecimalsDesc, sumDecimals, type CompanyFlowNode } from './toFlow';

/** Counterparties per list in the side summary; the rest are on the canvas and in the table. */
export const SUMMARY_TOP = 5;

/** «1 компания», «2 компании», «5 компаний». */
export function companiesLabel(count: number): string {
  const n = count % 100;
  const last = n % 10;
  const word =
    n > 10 && n < 20 ? 'компаний' : last === 1 ? 'компания' : last >= 2 && last <= 4 ? 'компании' : 'компаний';
  return `${count} ${word}`;
}

interface Row {
  id: string;
  name: string;
  amount: string;
}

/** Under the scheme: totals over the links shown (never the company's full turnover), who pays the company and whom it pays, largest first, as bars. */
export function GraphSummary({
  nodes,
  partial,
  onSelect,
}: {
  nodes: CompanyFlowNode[];
  /** has_more: the totals cover only the links the backend sent. */
  partial: boolean;
  onSelect: (selection: GraphSelection) => void;
}) {
  const rows = (pick: (n: CompanyFlowNode) => string | null): Row[] =>
    nodes
      .filter((n) => !n.data.isCenter && pick(n) !== null)
      .map((n) => ({
        id: n.id,
        name: n.data.node.display_name,
        amount: pick(n)!,
      }))
      .sort((a, b) => compareDecimalsDesc(a.amount, b.amount) || (a.id < b.id ? -1 : 1));
  const payers = rows((n) => n.data.paysCenter);
  const recipients = rows((n) => n.data.getsFromCenter);
  const max = Math.max(...[...payers, ...recipients].map((r) => approxAmount(r.amount)), 0);

  return (
    <section className="graph-summary" aria-label="Сводка по связям">
      {partial && (
        <p className="notice graph-summary__partial" role="note">
          {PARTIAL_SUMS_NOTE}
        </p>
      )}
      <div className="graph-card graph-summary__side">
        <Total direction="in" label="Получено по показанным связям" rows={payers} />
        <List title="Больше всего платят компании" direction="in" rows={payers} max={max} onSelect={onSelect} />
      </div>
      <div className="graph-card graph-summary__side">
        <Total direction="out" label="Заплачено по показанным связям" rows={recipients} />
        <List
          title="Больше всего получают от компании"
          direction="out"
          rows={recipients}
          max={max}
          onSelect={onSelect}
        />
      </div>
    </section>
  );
}

function Total({ direction, label, rows }: { direction: 'in' | 'out'; label: string; rows: Row[] }) {
  const total = sumDecimals(rows.map((r) => r.amount));
  return (
    <div className={`graph-summary__total graph-summary__total--${direction}`}>
      <span className="graph-summary__total-label">{label}</span>
      <span className="graph-summary__total-amount">{total === null ? '—' : formatRubShort(total)}</span>
      <span className="graph-summary__total-caption">
        {rows.length === 0 ? 'платежей на схеме нет' : companiesLabel(rows.length)}
      </span>
    </div>
  );
}

function List({
  title,
  direction,
  rows,
  max,
  onSelect,
}: {
  title: string;
  direction: 'in' | 'out';
  rows: Row[];
  max: number;
  onSelect: (selection: GraphSelection) => void;
}) {
  if (rows.length === 0) return null;
  return (
    <section className="graph-summary__list">
      <h3 className="graph-card__subtitle">{title}</h3>
      <ol>
        {rows.slice(0, SUMMARY_TOP).map((row) => (
          <li key={row.id}>
            <button
              type="button"
              className={`bar-row bar-row--${direction}`}
              onClick={() => onSelect({ kind: 'node', id: row.id })}
            >
              <span className="bar-row__name">{row.name}</span>
              <span className="bar-row__amount">{formatRubShort(row.amount)}</span>
              <span className="bar-row__track" aria-hidden="true">
                <span
                  className="bar-row__bar"
                  style={{
                    width: `${max > 0 ? Math.max(4, (approxAmount(row.amount) / max) * 100) : 0}%`,
                  }}
                />
              </span>
            </button>
          </li>
        ))}
      </ol>
      {rows.length > SUMMARY_TOP && (
        <p className="muted graph-summary__more">и ещё {companiesLabel(rows.length - SUMMARY_TOP)}</p>
      )}
    </section>
  );
}
