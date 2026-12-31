import { describe, expect, it } from 'vitest';
import { APPROACH_RUN, flowPath } from './FlowEdge';
import { CENTER_WIDTH, COLUMN_X, TILE_WIDTH } from './toFlow';

const tileEdge = COLUMN_X - TILE_WIDTH / 2;
const centerEdge = CENTER_WIDTH / 2;

describe('flowPath', () => {
  it('curves from the center and runs straight into a recipient', () => {
    const path = flowPath({ x: centerEdge, y: 10 }, { x: tileEdge, y: 300 }, 'target');
    expect(path.startsWith(`M${centerEdge},10 C`)).toBe(true);
    expect(path.endsWith(`${tileEdge - APPROACH_RUN},300 L${tileEdge},300`)).toBe(true);
  });

  it('leaves a payer straight and curves into the center', () => {
    const path = flowPath({ x: -tileEdge, y: -300 }, { x: -centerEdge, y: 0 }, 'source');
    expect(path.startsWith(`M${-tileEdge},-300 L${-tileEdge + APPROACH_RUN},-300 C`)).toBe(true);
    expect(path.endsWith(`${-centerEdge},0`)).toBe(true);
  });

  it('mirrors for a counterparty that gets paid back on the left', () => {
    const path = flowPath({ x: -centerEdge, y: 0 }, { x: -tileEdge, y: 200 }, 'target');
    expect(path.endsWith(`${-tileEdge + APPROACH_RUN},200 L${-tileEdge},200`)).toBe(true);
  });
});
