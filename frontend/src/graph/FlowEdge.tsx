import { BaseEdge, getBezierPath, type EdgeProps } from '@xyflow/react';
import type { LinkFlowEdge } from './toFlow';

/** Straight stretch of a line in front of a counterparty tile, so the arrow meets the tile head on. */
export const APPROACH_RUN = 90;

/**
 * Path of a line from the center to a counterparty (or back): a smooth curve from the center,
 * then a straight horizontal run into the counterparty tile. Every tile of a side stands in one
 * column and every line has its own point on the center, so lines of a side never cross.
 */
export function flowPath(
  from: { x: number; y: number },
  to: { x: number; y: number },
  counterparty: 'source' | 'target',
): string {
  const sign = to.x >= from.x ? 1 : -1;
  if (counterparty === 'source') {
    const kx = from.x + sign * APPROACH_RUN;
    const mid = (to.x - kx) / 2;
    return `M${from.x},${from.y} L${kx},${from.y} C${kx + mid},${from.y} ${to.x - mid},${to.y} ${to.x},${to.y}`;
  }
  const kx = to.x - sign * APPROACH_RUN;
  const mid = (kx - from.x) / 2;
  return `M${from.x},${from.y} C${from.x + mid},${from.y} ${kx - mid},${to.y} ${kx},${to.y} L${to.x},${to.y}`;
}

/** A payment line; the amount is on the tile. Links between two counterparties stay plain curves. */
export function FlowEdge(props: EdgeProps<LinkFlowEdge>) {
  const { sourceX, sourceY, targetX, targetY, sourcePosition, targetPosition, data } = props;
  const counterparty = data?.counterparty ?? null;
  const path = counterparty
    ? flowPath({ x: sourceX, y: sourceY }, { x: targetX, y: targetY }, counterparty)
    : getBezierPath({ sourceX, sourceY, targetX, targetY, sourcePosition, targetPosition })[0];
  return <BaseEdge id={props.id} path={path} markerEnd={props.markerEnd} style={props.style} interactionWidth={18} />;
}
