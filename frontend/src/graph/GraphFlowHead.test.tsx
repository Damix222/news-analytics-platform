import { render, screen, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import type { GraphEdge, GraphNode, GraphResponse } from '../api/types';
import { GraphFlowHead, fromCounterparties, toCounterparties } from './GraphFlowHead';
import { toFlow } from './toFlow';

const node = (id: string): GraphNode => ({
  node_id: id,
  company_id: id,
  display_name: `Компания ${id}`,
  profile_available: false,
  group_id: null,
  attention: 'not_assessed',
  reason_refs: [],
});

const edge = (id: string, payer: string, beneficiary: string, amount: string): GraphEdge => ({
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

function flowOf(edges: GraphEdge[], hasMore = false) {
  const ids = new Set(edges.flatMap((e) => [e.source_node_id, e.target_node_id]));
  const graph: GraphResponse = {
    center_company_id: 'C',
    scope: 'company',
    group_id: null,
    nodes: [...ids].map(node),
    edges,
    returned_edges: edges.length,
    has_more: hasMore,
    analysis_id: null,
  };
  return toFlow(graph);
}

const text = (el: HTMLElement) => el.textContent!.replace(/ /g, ' ');

describe('counterparty counts', () => {
  it('declines «контрагент» after «от» and «к»', () => {
    expect([1, 2, 5, 9, 11, 21, 101, 111].map(fromCounterparties)).toEqual([
      'от 1 контрагента',
      'от 2 контрагентов',
      'от 5 контрагентов',
      'от 9 контрагентов',
      'от 11 контрагентов',
      'от 21 контрагента',
      'от 101 контрагента',
      'от 111 контрагентов',
    ]);
    expect([1, 2, 9, 11, 21].map(toCounterparties)).toEqual([
      'к 1 контрагенту',
      'к 2 контрагентам',
      'к 9 контрагентам',
      'к 11 контрагентам',
      'к 21 контрагенту',
    ]);
  });
});

describe('GraphFlowHead', () => {
  const edges = [
    edge('in', 'P', 'C', '169600000.00'),
    ...Array.from({ length: 9 }, (_, i) => edge(`out${i}`, 'C', `R${i}`, `${(i + 1) * 10000000}.00`)),
  ];

  it('shows totals and the real number of counterparties on the scheme', () => {
    render(<GraphFlowHead nodes={flowOf(edges).nodes} partial={false} legend />);
    const head = screen.getByRole('region', { name: 'Итоги по схеме' });
    expect(text(head)).toContain('Входящие платежи 169,6 млн ₽от 1 контрагента');
    expect(text(head)).toContain('Исходящие платежи 450 млн ₽к 9 контрагентам');
    expect(within(head).queryByText('по показанным связям')).not.toBeInTheDocument();
    expect(within(head).getByRole('list', { name: 'Обозначения' })).toHaveTextContent('Входящий платёж');
  });

  it('says the totals cover only the links shown when the backend has more', () => {
    render(<GraphFlowHead nodes={flowOf(edges, true).nodes} partial legend={false} />);
    const head = screen.getByRole('region', { name: 'Итоги по схеме' });
    expect(within(head).getAllByText('по показанным связям')).toHaveLength(2);
    expect(within(head).queryByRole('list')).not.toBeInTheDocument();
  });

  it('counts a two-way counterparty on both sides and handles an empty side', () => {
    render(
      <GraphFlowHead
        nodes={flowOf([edge('a', 'T', 'C', '5.00'), edge('b', 'C', 'T', '7.00')]).nodes}
        partial={false}
        legend
      />,
    );
    const head = text(screen.getByRole('region', { name: 'Итоги по схеме' }));
    expect(head).toContain('от 1 контрагента');
    expect(head).toContain('к 1 контрагенту');
    render(<GraphFlowHead nodes={flowOf([edge('o', 'C', 'R', '1.00')]).nodes} partial={false} legend />);
    expect(screen.getByText('на схеме нет плательщиков')).toBeInTheDocument();
  });
});
