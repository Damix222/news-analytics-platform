import { describe, expect, it } from 'vitest';
import { createApiClient } from '../client';
import { ApiError } from '../errors';
import type { BusinessInsight, EvidenceLinkedItem } from '../types';
import sharedQueued from '../../../../data/fixtures/contracts/v0.2/analysis-queued.json';
import sharedBankEvidence from '../../../../data/fixtures/contracts/v0.2/bank-evidence-unreviewed.json';
import sharedInsight from '../../../../data/fixtures/contracts/v0.2/business-insight.json';
import sharedTrace from '../../../../data/fixtures/contracts/v0.2/trace-response.json';
import { createFixtureTransport } from './transport';

const client = (actorId: string | null = 'demo_cfo') =>
  createApiClient(createFixtureTransport({ getDemoActorId: () => actorId }));

async function errorOf(promise: Promise<unknown>) {
  const error = await promise.catch((e: unknown) => e);
  expect(error).toBeInstanceOf(ApiError);
  return error as ApiError;
}

describe('fixture transport', () => {
  it('answers 401 without a known demo actor, except health', async () => {
    await expect(client(null).health()).resolves.toEqual({ status: 'ok' });
    expect((await errorOf(client(null).getMe())).status).toBe(401);
    expect((await errorOf(client('someone').listCompanies())).status).toBe(401);
  });

  it('reports mock capabilities: fixtures never call a model', async () => {
    await expect(client().getCapabilities()).resolves.toEqual({ analysis_execution_mode: 'mock' });
    expect((await errorOf(client(null).getCapabilities())).status).toBe(401);
  });

  it('returns the actor role from the server side', async () => {
    expect((await client('demo_ceo').getMe()).role).toBe('ceo');
  });

  it('lists only synthetic companies', async () => {
    const page = await client().listCompanies({ large_only: false });
    expect(page.total).toBe(2);
    expect(page.items.every((c) => c.company_id.startsWith('U_DEMO_'))).toBe(true);
  });

  it('defaults to large_only=true like the backend', async () => {
    // Shared fixtures have is_large_business=null: none passes the default filter.
    expect((await client().listCompanies()).total).toBe(0);
  });

  it('rejects limit=0 with 422 like the backend', async () => {
    expect((await errorOf(client().listCompanies({ limit: 0 }))).status).toBe(422);
    expect((await errorOf(client().listNews({ company_id: 'U_DEMO_001', limit: 0 }))).status).toBe(422);
  });

  it('serves the shared contract fixtures', async () => {
    const page = await client('demo_cfo').listNews({ company_id: 'U_DEMO_001' });
    expect(page.ranking_as_of).toBe('2026-10-20T12:00:00+03:00');
    expect(page.items.map((i) => i.news.news_id)).toEqual(['news_demo_001', 'news_demo_fe_undated']);
    expect(page.items[0]!.rank_score).toBe(7);
    // The shared ranked item belongs to U_DEMO_001 only.
    const other = await client().listNews({ company_id: 'U_DEMO_002' });
    expect(other.items.map((i) => i.news.news_id)).toEqual(['news_demo_fe_undated']);
  });

  it('NEWS-WHY-02: ranks one article exactly like its feed row', async () => {
    for (const actorId of ['demo_ceo', 'demo_cfo']) {
      const page = await client(actorId).listNews({ company_id: 'U_DEMO_001' });
      for (const row of page.items) {
        await expect(
          client(actorId).getNewsRanking(row.news.news_id, { company_id: 'U_DEMO_001' }),
        ).resolves.toEqual(row);
      }
    }
    const missing = { company_id: 'U_DEMO_002' };
    expect((await errorOf(client().getNewsRanking('news_demo_001', missing))).status).toBe(404);
    expect((await errorOf(client().getNewsRanking('news_missing', { company_id: 'U_DEMO_001' }))).status).toBe(404);
    expect((await errorOf(client().getNewsRanking('news_demo_001', { company_id: 'U_OTHER' }))).status).toBe(403);
    expect((await errorOf(client(null).getNewsRanking('news_demo_001', { company_id: 'U_DEMO_001' }))).status).toBe(401);
    const group = { company_id: 'U_DEMO_001', scope: 'group' as const };
    expect((await errorOf(client().getNewsRanking('news_demo_001', group))).status).toBe(409);
  });

  it('has no duplicate articles in the feed', async () => {
    for (const companyId of ['U_DEMO_001', 'U_DEMO_002']) {
      const { items } = await client().listNews({ company_id: companyId });
      for (const key of ['news_id', 'source_url', 'content_fingerprint'] as const) {
        const values = items.map((i) => i.news[key]);
        expect(new Set(values).size).toBe(values.length);
      }
    }
  });

  it('drops a role_priority reason written for another role', async () => {
    const [first] = (await client('demo_ceo').listNews({ company_id: 'U_DEMO_001' })).items;
    expect(first!.role).toBe('ceo');
    expect(first!.relevance_reasons.map((r) => r.feature)).not.toContain('role_priority');
    expect(first!.rank_score).toBe(5);
    expect(first!.relevance_level).toBe('medium');
    const [cfoFirst] = (await client('demo_cfo').listNews({ company_id: 'U_DEMO_001' })).items;
    expect(cfoFirst).toMatchObject({ rank_score: 7, relevance_level: 'high' });
  });

  it('pages the feed and keeps the ranking snapshot', async () => {
    const api = client();
    const first = await api.listNews({ company_id: 'U_DEMO_001', limit: 1 });
    const second = await api.listNews({
      company_id: 'U_DEMO_001',
      limit: 1,
      offset: 1,
      ranking_as_of: first.ranking_as_of,
    });
    expect(first.total).toBe(2);
    expect(second.items[0]!.news.news_id).toBe('news_demo_fe_undated');
    expect(second.ranking_as_of).toBe(first.ranking_as_of);
  });

  it('rejects scope=group with 409 group_analysis_not_enabled', async () => {
    const error = await errorOf(client().listNews({ company_id: 'U_DEMO_001', scope: 'group' }));
    expect(error).toMatchObject({ status: 409, code: 'group_analysis_not_enabled' });
  });

  it('denies companies outside the allowlist with 403', async () => {
    expect(await errorOf(client().getCompany('U_10101'))).toMatchObject({ status: 403, code: 'company_access_denied' });
  });

  it('builds a news page whose rank_score equals the sum of reasons', async () => {
    const page = await client().listNews({ company_id: 'U_DEMO_001' });
    expect(page.ranking_version).toBe('ranker_v1');
    expect(page.ranking_as_of).toBeTruthy();
    for (const item of page.items) {
      expect(item.rank_score).toBe(item.relevance_reasons.reduce((sum, r) => sum + r.points, 0));
    }
    const scores = page.items.map((i) => i.rank_score);
    expect(scores).toEqual([...scores].sort((a, b) => b - a));
  });

  it('never invents an article for an imported URL', async () => {
    expect((await errorOf(client().importNews({ url: 'https://example.org/x' }))).status).toBe(502);
  });

  it('runs an analysis to a mock insight with consistent source_refs', async () => {
    const api = client();
    const created = await api.createAnalysis({ company_id: 'U_DEMO_002', news_id: 'news_demo_001', scope: 'company' });
    expect(created.status).toBe('queued');
    expect(created.insight).toBeNull();

    const done = await api.getAnalysis(created.analysis_id);
    expect(done.status).toBe('completed');
    expect(done.llm_mode).toBe('mock');
    const insight = done.insight as BusinessInsight;
    expect(insight.llm_mode).toBe('mock');

    const claims = new Map(insight.claims.map((c) => [c.claim_id, c]));
    const items: EvidenceLinkedItem[] = [
      insight.event_summary,
      insight.why_relevant,
      ...insight.risks,
      ...insight.opportunities,
      ...insight.possible_actions,
    ];
    for (const item of items) {
      const union = [...new Set(item.claim_ids.flatMap((id) => claims.get(id)!.source_refs))].sort();
      expect(item.source_refs).toEqual(union);
      const hasHypothesis = item.claim_ids.some((id) => claims.get(id)!.kind === 'ai_hypothesis');
      expect(item.epistemic_status).toBe(hasHypothesis ? 'hypothesis' : 'supported');
    }
    // U_DEMO_002 has no loan flag, so it must not be cited.
    expect(JSON.stringify(insight)).not.toContain('CL_PRODUCT_LOA_MARK');
  });

  it('hides another actor analysis', async () => {
    const transport = (() => {
      let actor = 'demo_cfo';
      const t = createFixtureTransport({ getDemoActorId: () => actor });
      return { api: createApiClient(t), switchTo: (id: string) => (actor = id) };
    })();
    const created = await transport.api.createAnalysis({ company_id: 'U_DEMO_001', news_id: 'news_demo_001', scope: 'company' });
    transport.switchTo('demo_ceo');
    expect((await errorOf(transport.api.getAnalysis(created.analysis_id))).status).toBe(404);
  });

  it('serves only the shared synthetic bank evidence', async () => {
    expect((await errorOf(client().getBankEvidence('ev_1'))).status).toBe(404);
    const evidence = await client().getBankEvidence('evidence_demo_001');
    expect(evidence).toEqual(sharedBankEvidence);
    expect(evidence.review_status).toBe('unreviewed');
  });

  it('uses the shared queued status and business insight for their company and article', async () => {
    const api = client('demo_ceo');
    const created = await api.createAnalysis({ company_id: 'U_DEMO_001', news_id: 'news_demo_001', scope: 'company' });
    expect(created).toMatchObject({ ...sharedQueued, analysis_id: created.analysis_id, created_at: created.created_at, updated_at: created.updated_at });

    const done = await api.getAnalysis(created.analysis_id);
    expect(done.status).toBe('completed');
    expect(done.insight).toEqual({
      ...sharedInsight,
      analysis_id: created.analysis_id,
      role: 'ceo',
      generated_at: done.insight!.generated_at,
    });
  });

  it('serves the shared trace steps for an analysis, in step_index order', async () => {
    const api = client('demo_ceo');
    expect((await errorOf(api.getAnalysisTrace('analysis_missing'))).status).toBe(404);
    const created = await api.createAnalysis({ company_id: 'U_DEMO_001', news_id: 'news_demo_001', scope: 'company' });
    const { items } = await api.getAnalysisTrace(created.analysis_id);

    expect(items.map((step) => step.step_index)).toEqual([0, 1]);
    expect(items.every((step) => step.analysis_id === created.analysis_id)).toBe(true);
    const { trace_id: _sharedId, analysis_id: _sharedAnalysis, ...sharedStep } = sharedTrace.items[0]!;
    expect(items[0]).toMatchObject(sharedStep);
    expect(items[1]).toMatchObject({ phase: 'tool_call', source_refs: ['company:U_DEMO_001'] });
  });
});

describe('fixture questions', () => {
  it('answers a question about a completed analysis with a synthetic answer citing its claim', async () => {
    const api = client('demo_ceo');
    const company = (await api.listCompanies({ large_only: false })).items[0]!;
    const news = (await api.listNews({ company_id: company.company_id })).items[0]!.news;
    const created = await api.createAnalysis({ company_id: company.company_id, news_id: news.news_id, scope: 'company' });
    const analysis = await api.getAnalysis(created.analysis_id);
    const queued = await api.askQuestion(created.analysis_id, { question: 'Что проверить?' });
    expect(queued).toMatchObject({ status: 'queued', answer: null, claim_refs: [], error: null });
    const done = await api.getQuestion(created.analysis_id, queued.question_id);
    expect(done.status).toBe('completed');
    expect(done.answer).toMatch(/^Синтетический ответ фикстуры/);
    expect(done.answer).toContain('[1]');
    const claimIds = analysis.insight!.claims.map((c) => c.claim_id);
    expect(done.claim_refs.every((id) => claimIds.includes(id))).toBe(true);
    expect((await errorOf(api.askQuestion(created.analysis_id, { question: ' ' }))).status).toBe(422);
  });
});
