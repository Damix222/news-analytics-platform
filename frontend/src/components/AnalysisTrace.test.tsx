import { fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import traceResponse from '../../../data/fixtures/contracts/v0.2/trace-response.json';
import { api } from '../api';
import type { AgentTrace, TraceResponse } from '../api/types';
import { AnalysisTrace } from './AnalysisTrace';
import { SourceDrawerProvider } from './SourceDrawer';

const base = (structuredClone(traceResponse) as TraceResponse).items[0]!;
const step = (index: number, toolName: string | null): AgentTrace => ({
  ...base,
  trace_id: `t${index}`,
  step_index: index,
  phase: 'tool_call',
  tool_name: toolName,
  summary: `Шаг ${index}`,
  source_refs: [],
});

describe('AnalysisTrace tool names', () => {
  afterEach(() => vi.restoreAllMocks());

  it('shows known tools by human name and keeps unknown ones technical', async () => {
    vi.spyOn(api, 'getAnalysisTrace').mockResolvedValue({
      items: [
        step(0, 'get_graph_links'),
        step(1, 'search_bank_analytics'),
        step(2, 'llm_complete'),
        step(3, 'new_tool'),
        step(4, null),
        step(5, '__proto__'),
        step(6, 'constructor'),
      ],
    });
    render(
      <SourceDrawerProvider company={null} news={[]}>
        <AnalysisTrace analysisId="analysis_demo_001" />
      </SourceDrawerProvider>,
    );
    fireEvent.click(screen.getByText('Как получен вывод'));

    const items = await screen.findAllByRole('listitem');
    expect(within(items[0]!).getByText('Связи компании в графе платежей')).toHaveAttribute('title', 'get_graph_links');
    expect(within(items[1]!).getByText('Поиск в материалах Альфа-Банка')).toBeInTheDocument();
    expect(within(items[2]!).getByText('Запрос к модели AI')).toBeInTheDocument();
    expect(within(items[0]!).queryByText('get_graph_links')).not.toBeInTheDocument();
    // An unknown tool is never given a guessed label.
    expect(within(items[3]!).getByText('new_tool').tagName).toBe('CODE');
    expect(items[4]!.querySelector('.trace__head code')).toBeNull();
    // Inherited object keys are not labels either.
    expect(within(items[5]!).getByText('__proto__').tagName).toBe('CODE');
    expect(within(items[6]!).getByText('constructor').tagName).toBe('CODE');
  });
});
