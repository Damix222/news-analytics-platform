/**
 * SYNTHETIC fixtures for UI development without a backend.
 *
 * Actors, companies and news come from the shared contract fixtures in
 * data/fixtures/contracts/v0.2/ (the same JSON the backend pytest validates).
 * Only what has no shared file is defined here: a separate undated article for
 * the feed, the graph, the trace and a fallback "insight" (llm_mode = "mock") for
 * the company/article pairs the shared business-insight.json does not cover.
 * Nothing is derived from the provided CSV/PDF data; nothing is real analytics.
 */
import actorCeo from '../../../../data/fixtures/contracts/v0.2/actor-ceo.json';
import actorCfo from '../../../../data/fixtures/contracts/v0.2/actor-cfo.json';
import analysisQueued from '../../../../data/fixtures/contracts/v0.2/analysis-queued.json';
import bankEvidenceUnreviewed from '../../../../data/fixtures/contracts/v0.2/bank-evidence-unreviewed.json';
import sharedInsight from '../../../../data/fixtures/contracts/v0.2/business-insight.json';
import capabilitiesMock from '../../../../data/fixtures/contracts/v0.2/capabilities-mock.json';
import companiesPage from '../../../../data/fixtures/contracts/v0.2/companies-page.json';
import sharedNews from '../../../../data/fixtures/contracts/v0.2/news.json';
import sharedNewsPage from '../../../../data/fixtures/contracts/v0.2/news-page.json';
import sharedTrace from '../../../../data/fixtures/contracts/v0.2/trace-response.json';
import type {
  ActorContext,
  AgentTrace,
  AnalysisStatus,
  BankEvidence,
  BusinessInsight,
  Capabilities,
  Claim,
  CompanyProfile,
  EvidenceLinkedItem,
  GraphResponse,
  NewsItem,
  NewsPage,
  RankedNews,
  RelevanceLevel,
  Role,
  TraceResponse,
} from '../types';

const sharedPage = sharedNewsPage as NewsPage;

export const FIXTURE_RANKING_AS_OF = sharedPage.ranking_as_of;

export const fixtureActors: ActorContext[] = [actorCeo as ActorContext, actorCfo as ActorContext];

export const fixtureCapabilities = capabilitiesMock as Capabilities;

export const fixtureCompanies: CompanyProfile[] = (companiesPage as { items: CompanyProfile[] }).items;

/**
 * Frontend-only article for the "unknown date / no source / no topics" case.
 * Shared news-undated.json repeats source_url and content_fingerprint of news.json
 * (it tests the DTO shape), so putting both into one feed would show a duplicate.
 */
const frontendUndatedNews: NewsItem = {
  news_id: 'news_demo_fe_undated',
  title: 'Синтетическая новость без даты публикации',
  body_text: 'Вымышленный материал для проверки интерфейса: дата публикации и источник неизвестны. Не реальная новость.',
  source_url: 'https://example.org/synthetic-frontend-undated-news',
  source_name: null,
  published_at: null,
  fetched_at: '2026-10-20T12:00:00+03:00',
  summary: null,
  topics: [],
  content_fingerprint: 'synthetic-fe-undated-001',
};

export const fixtureNews: NewsItem[] = [sharedNews as NewsItem, frontendUndatedNews];

/**
 * Feed entry for the frontend-only undated article, so it is shown with no reasons and zero points (no invented ranking).
 */
function unrankedEntry(news: NewsItem, companyId: string, role: Role): RankedNews {
  return {
    news,
    relevance_level: 'low',
    rank_score: 0,
    ranking_version: 'ranker_v1',
    relevance_reasons: [],
    company_id: companyId,
    role,
  };
}

/** ranker_v1 thresholds: high from 6 points, medium 3–5, low 0–2. */
function relevanceLevel(score: number): RelevanceLevel {
  return score >= 6 ? 'high' : score >= 3 ? 'medium' : 'low';
}

/**
 * Feed in contract order (rank_score DESC, published_at DESC NULLS LAST, …).
 * Shared ranked items belong to their own company only. A role_priority reason
 * written for another role is dropped; rank_score and relevance_level are recomputed.
 */
export function fixtureRankedNews(company: CompanyProfile, role: Role): RankedNews[] {
  const ranked = sharedPage.items
    .filter((item) => item.company_id === company.company_id)
    .map((item) => {
      const reasons =
        item.role === role ? item.relevance_reasons : item.relevance_reasons.filter((r) => r.feature !== 'role_priority');
      const score = reasons.reduce((sum, r) => sum + r.points, 0);
      return { ...item, role, relevance_reasons: reasons, rank_score: score, relevance_level: relevanceLevel(score) };
    });
  return [...ranked, unrankedEntry(frontendUndatedNews, company.company_id, role)];
}

export function fixtureGraph(company: CompanyProfile): GraphResponse {
  const id = company.company_id;
  return {
    center_company_id: id,
    scope: 'company',
    group_id: company.group_id,
    nodes: [
      { node_id: id, company_id: id, display_name: company.display_name, profile_available: true, group_id: company.group_id, attention: 'not_assessed', reason_refs: [] },
      { node_id: 'U_DEMO_OTHER', company_id: 'U_DEMO_OTHER', display_name: 'Синтетический контрагент U_DEMO_OTHER', profile_available: false, group_id: null, attention: 'not_assessed', reason_refs: [] },
      { node_id: 'U_DEMO_PAYER', company_id: 'U_DEMO_PAYER', display_name: 'Синтетический контрагент U_DEMO_PAYER', profile_available: false, group_id: null, attention: 'not_assessed', reason_refs: [] },
    ],
    edges: [
      { edge_id: `edge_demo_${id}_out`, source_node_id: id, target_node_id: 'U_DEMO_OTHER', pay_amount: '50000', pay_count: 3, record_count: 1, is_intra_group: null, source: 'payments_csv', reason_refs: [] },
      { edge_id: `edge_demo_${id}_in`, source_node_id: 'U_DEMO_PAYER', target_node_id: id, pay_amount: '125000.50', pay_count: 7, record_count: 2, is_intra_group: null, source: 'payments_csv', reason_refs: [] },
    ],
    returned_edges: 2,
    has_more: false,
    analysis_id: null,
  };
}

/** Shape of a freshly accepted analysis (status=queued, insight=null, llm_mode=mock). */
export const fixtureAnalysisQueued = analysisQueued as AnalysisStatus;

/** Unreviewed OCR fragment: may be shown as a source, never as a confirmed bank position. */
export const fixtureBankEvidence: BankEvidence[] = [bankEvidenceUnreviewed as BankEvidence];

/**
 * Insight for an analysis. The shared business-insight.json is written for one
 * company/article pair, so it is used only for that pair (with this analysis'
 * id, the actor role and time); other pairs get the frontend fallback below.
 */
export function fixtureAnalysisInsight(
  analysisId: string,
  company: CompanyProfile,
  role: Role,
  newsId: string,
  generatedAt: string,
): BusinessInsight {
  const shared = sharedInsight as BusinessInsight;
  if (shared.company_id === company.company_id && shared.news_id === newsId) {
    return { ...structuredClone(shared), analysis_id: analysisId, role, generated_at: generatedAt };
  }
  return fixtureInsight(analysisId, company, role, newsId, generatedAt);
}

export function fixtureInsight(
  analysisId: string,
  company: CompanyProfile,
  role: Role,
  newsId: string,
  generatedAt: string,
): BusinessInsight {
  const companyId = company.company_id;
  const newsRef = `news:${newsId}`;
  const loanRef = `company:${companyId}:CL_PRODUCT_LOA_MARK`;
  // Only cite the loan flag when the (synthetic) profile actually has it.
  const hasLoan = company.product_flags.loa === true;
  const impactRefs = hasLoan ? [loanRef, newsRef].sort() : [newsRef];
  const claims: Claim[] = [
    { claim_id: 'claim_demo_news', kind: 'news_fact', text: 'Новость касается условий кредитования', source_refs: [newsRef], uncertainty: null },
    ...(hasLoan
      ? [{ claim_id: 'claim_demo_loan', kind: 'company_fact' as const, text: 'У компании отмечен кредитный продукт', source_refs: [loanRef], uncertainty: null }]
      : []),
    {
      claim_id: 'claim_demo_impact',
      kind: 'ai_hypothesis',
      text: 'Изменения могут затрагивать будущие решения о финансировании',
      source_refs: impactRefs,
      uncertainty: 'Условия конкретных договоров неизвестны',
    },
  ];
  const hypothesis = (item_id: string, text: string): EvidenceLinkedItem => ({
    item_id,
    text,
    claim_ids: ['claim_demo_impact'],
    source_refs: impactRefs,
    epistemic_status: 'hypothesis',
  });

  return {
    analysis_id: analysisId,
    company_id: companyId,
    scope: 'company',
    role,
    news_id: newsId,
    event_summary: {
      item_id: 'item_event_1',
      text: 'В синтетической новости рассматриваются изменения условий кредитования',
      claim_ids: ['claim_demo_news'],
      source_refs: [newsRef],
      epistemic_status: 'supported',
    },
    why_relevant: {
      item_id: 'item_relevance_1',
      text: hasLoan
        ? 'В синтетическом профиле отмечен кредитный продукт; условия финансирования могут требовать внимания'
        : 'Условия кредитования могут влиять на будущие решения о финансировании',
      claim_ids: hasLoan ? ['claim_demo_loan', 'claim_demo_impact'] : ['claim_demo_impact'],
      source_refs: impactRefs,
      epistemic_status: 'hypothesis',
    },
    risks: [hypothesis('item_risk_1', 'Условия финансирования могут повлиять на решения о новых заимствованиях')],
    opportunities: [],
    possible_actions: [hypothesis('item_action_1', 'Проверить применимость изменения к условиям собственных договоров')],
    claims,
    bank_position: { status: 'not_found', summary: null, claim_ids: [], evidence_ids: [] },
    limitations: [
      'Синтетическая фикстура: банковская позиция не проверялась',
      'Неизвестны условия кредитных договоров',
      ...(hasLoan ? [] : ['В профиле нет подтверждённого признака кредитного продукта']),
    ],
    graph_highlights: [],
    generated_at: generatedAt,
    llm_mode: 'mock',
  };
}

/**
 * Trace of an analysis: the shared trace-response.json steps (re-bound to this
 * analysis) plus one synthetic tool step that exercises a `company:` source chip.
 */
export function fixtureTrace(analysisId: string, companyId: string, at: string): AgentTrace[] {
  const shared = (sharedTrace as TraceResponse).items.map((step) => ({
    ...structuredClone(step),
    trace_id: `trace_${analysisId}_${step.step_index}`,
    analysis_id: analysisId,
  }));
  const next = Math.max(-1, ...shared.map((step) => step.step_index)) + 1;
  return [
    ...shared,
    {
      trace_id: `trace_${analysisId}_${next}`,
      analysis_id: analysisId,
      step_index: next,
      phase: 'tool_call',
      tool_name: 'get_company_profile',
      status: 'succeeded',
      summary: 'Синтетический шаг фикстуры: профиль компании получен',
      source_refs: [`company:${companyId}`],
      started_at: at,
      finished_at: at,
      error_code: null,
    },
  ];
}
