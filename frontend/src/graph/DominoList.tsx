import { DominoTile, tileStyle } from './CompanyNode';
import type { GraphSelection } from './GraphDetails';
import type { CompanyFlowNode } from './toFlow';

/**
 * Phones: the same tiles in one column, read top to bottom: who pays, the company, whom it pays.
 * No lines to follow across a small screen; the direction is in the group titles.
 */
export function DominoList({
  nodes,
  selectedId,
  onSelect,
}: {
  nodes: CompanyFlowNode[];
  selectedId: string | null;
  onSelect: (selection: GraphSelection) => void;
}) {
  // Same columns as the canvas: x < 0 pays the company (or mostly pays), x > 0 receives.
  // A wrapped side reads column by column from the center, as ordered by amount.
  const byY = (a: CompanyFlowNode, b: CompanyFlowNode) =>
    Math.abs(a.position.x) - Math.abs(b.position.x) || a.position.y - b.position.y;
  const center = nodes.find((n) => n.data.isCenter);
  const payers = nodes.filter((n) => !n.data.isCenter && n.data.role !== 'other' && n.position.x < 0).sort(byY);
  const recipients = nodes.filter((n) => !n.data.isCenter && n.data.role !== 'other' && n.position.x > 0).sort(byY);
  const others = nodes.filter((n) => n.data.role === 'other');

  const tile = (n: CompanyFlowNode) => (
    <li key={n.id}>
      <button
        type="button"
        className="domino-button"
        data-id={n.id}
        style={tileStyle(n.data)}
        aria-pressed={selectedId === n.id}
        onClick={() => onSelect({ kind: 'node', id: n.id })}
      >
        <DominoTile data={n.data} selected={selectedId === n.id} />
      </button>
    </li>
  );

  return (
    <div className="domino-list" aria-label="Схема финансовых связей">
      {payers.length > 0 && (
        <section className="domino-list__group domino-list__group--in">
          <h3 className="domino-list__title">Платят компании</h3>
          <ol>{payers.map(tile)}</ol>
          <span className="domino-list__arrow" aria-hidden="true" />
        </section>
      )}
      {center && <ol className="domino-list__center">{tile(center)}</ol>}
      {recipients.length > 0 && (
        <section className="domino-list__group domino-list__group--out">
          <span className="domino-list__arrow" aria-hidden="true" />
          <h3 className="domino-list__title">Получают от компании</h3>
          <ol>{recipients.map(tile)}</ol>
        </section>
      )}
      {others.length > 0 && (
        <section className="domino-list__group">
          <h3 className="domino-list__title">Без прямых платежей с компанией</h3>
          <ol>{others.map(tile)}</ol>
        </section>
      )}
    </div>
  );
}
