/**
 * Public DTOs of API v0.2, mirrored 1:1 from docs/DATA_CONTRACTS.md §3 and
 * docs/API_CONTRACTS.md. Field names, nullability and string IDs/amounts must
 * not be changed here without agreeing the contract with the backend first.
 * Once the backend publishes openapi.json, it becomes the source of truth.
 */

/** Opaque string identifiers (`U_…`, `news_…`, `analysis_…`). Never numbers. */
export type Id = string;
/** Decimal amount serialized as a JSON string, e.g. "16461799989". Unit is TBD. */
export type DecimalString = string;
/** ISO 8601 timestamp with timezone. */
export type DateTimeString = string;
/** Calendar date `YYYY-MM-DD`. */
export type DateString = string;

export type Scope = 'company' | 'group';
export type Role = 'ceo' | 'cfo';
export type LlmMode = 'live' | 'mock' | 'replay';

// ---------------------------------------------------------------- errors

export type ValidationLocation = 'body' | 'query' | 'path' | 'header' | 'cookie' | 'request';

export interface ValidationIssue {
  location: ValidationLocation;
  message: string;
}

export interface ErrorDetail {
  /** Open list: known values are in dictionaries.ts; show `message` for unknown ones. */
  code: string;
  message: string;
  details: ValidationIssue[] | null;
}

/** Unified error envelope, see backend/app/contracts/errors.py. */
export interface ErrorResponse {
  error: ErrorDetail;
  request_id: string;
}

/** `{code, message}` inside failed jobs/analyses/questions. */
export interface TaskError {
  code: string;
  message: string;
}

// ---------------------------------------------------------------- common

export interface Page<T> {
  items: T[];
  total: number;
  limit: number;
  offset: number;
}

export interface HealthResponse {
  status: 'ok';
}

// ---------------------------------------------------------------- §3.6 ActorContext

export interface ActorContext {
  actor_id: Id;
  role: Role;
  allowed_company_ids: Id[];
  demo: boolean;
}

// ---------------------------------------------------------------- GET /capabilities

/** Server analysis mode from Settings; the result's llm_mode stays the truth after a run. */
export type AnalysisExecutionMode = 'disabled' | 'mock' | 'live';

export interface Capabilities {
  analysis_execution_mode: AnalysisExecutionMode;
}

// ---------------------------------------------------------------- §3.1 CompanyProfile

export type ProductFlag = 'rko' | 'gar' | 'loa' | 'lea' | 'dep' | 'zpp' | 'factoring';

export interface DataQuality {
  profile_complete: boolean;
  warnings: string[];
}

export interface CompanyProfile {
  company_id: Id;
  display_name: string;
  group_id: Id | null;
  client_type: string | null;
  okved_code: string | null;
  okved_name: string | null;
  revenue_amount: DecimalString | null;
  is_large_business: boolean | null;
  city: string | null;
  region: string | null;
  employee_fns_band: string | null;
  employee_spark_band: string | null;
  product_flags: Record<ProductFlag, boolean | null>;
  fts_flag: boolean | null;
  fts_country_name: string | null;
  data_quality: DataQuality;
}

// ---------------------------------------------------------------- §3.2 graph

export type NodeAttention = 'not_assessed' | 'flagged' | 'no_signal' | 'insufficient_data';

export interface FinancialLink {
  edge_id: Id;
  payer_id: Id;
  beneficiary_id: Id;
  pay_amount: DecimalString;
  pay_count: number;
  record_count: number;
  source: 'payments_csv';
}

export interface GraphNode {
  node_id: Id;
  company_id: Id;
  display_name: string;
  profile_available: boolean;
  group_id: Id | null;
  attention: NodeAttention;
  reason_refs: string[];
}

export interface GraphEdge {
  edge_id: Id;
  /** = payer */
  source_node_id: Id;
  /** = beneficiary */
  target_node_id: Id;
  pay_amount: DecimalString;
  pay_count: number;
  record_count: number;
  is_intra_group: boolean | null;
  source: 'payments_csv';
  reason_refs: string[];
}

export interface GraphResponse {
  center_company_id: Id;
  scope: Scope;
  group_id: Id | null;
  nodes: GraphNode[];
  edges: GraphEdge[];
  returned_edges: number;
  has_more: boolean;
  analysis_id: Id | null;
}

// ---------------------------------------------------------------- §3.3 news

export interface NewsItem {
  news_id: Id;
  title: string;
  body_text: string;
  source_url: string;
  source_name: string | null;
  published_at: DateTimeString | null;
  fetched_at: DateTimeString;
  summary: string | null;
  /** Open list until the topic dictionary is agreed; known values in dictionaries.ts. */
  topics: string[];
  content_fingerprint: string;
}

export type RelevanceLevel = 'high' | 'medium' | 'low';
export type RankingVersion = 'ranker_v1';

/** Closed list of ranker_v1 features (DATA_CONTRACTS §3.3, confirmed by backend). */
export type RelevanceFeature =
  | 'industry_match'
  | 'product_match'
  | 'counterparty_match'
  | 'region_match'
  | 'role_priority'
  | 'freshness';

export interface RelevanceReason {
  feature: RelevanceFeature;
  explanation: string;
  source_ref: string | null;
  points: number;
}

export interface RankedNews {
  news: NewsItem;
  relevance_level: RelevanceLevel;
  /** Heuristic sort score 0–16, NOT a probability or damage forecast. */
  rank_score: number;
  ranking_version: RankingVersion;
  relevance_reasons: RelevanceReason[];
  company_id: Id;
  role: Role;
}

export interface NewsPage extends Page<RankedNews> {
  ranking_as_of: DateTimeString;
  ranking_version: RankingVersion;
}

export interface ImportNewsRequest {
  url: string;
}

export interface RefreshNewsRequest {
  source_ids: Id[] | null;
}

// ---------------------------------------------------------------- jobs

export type JobState = 'queued' | 'running' | 'completed' | 'failed';

export interface JobAccepted {
  job_id: Id;
  status: JobState;
}

export interface JobStatus {
  job_id: Id;
  status: JobState;
  /** Shape is given only by example (`{imported, duplicates, failed}`); not fixed yet. */
  result: Record<string, unknown> | null;
  error: TaskError | null;
}

// ---------------------------------------------------------------- §3.4 BankEvidence

export interface BankEvidence {
  evidence_id: Id;
  document_id: Id;
  document_title: string;
  document_date: DateString | null;
  /** 1-based. */
  page_number: number;
  chunk_index: number;
  text: string;
  extraction_method: 'ocr' | 'text_layer';
  review_status: 'unreviewed' | 'reviewed' | 'rejected';
  source_kind: 'bank_pdf';
}

// ---------------------------------------------------------------- §3.5 insight

export type ClaimKind =
  | 'news_fact'
  | 'company_fact'
  | 'payment_fact'
  | 'bank_analysis'
  | 'ai_hypothesis';

/** `news:{id}` | `company:{id}:{csv_field}` | `payment:{edge_id}` | `bank:{evidence_id}` */
export type SourceRef = string;

export interface Claim {
  claim_id: Id;
  kind: ClaimKind;
  text: string;
  /** Non-empty, unique. */
  source_refs: SourceRef[];
  uncertainty: string | null;
}

export type EpistemicStatus = 'supported' | 'hypothesis';

export interface EvidenceLinkedItem {
  item_id: Id;
  text: string;
  claim_ids: Id[];
  /** Sorted union of source_refs of the referenced claims. */
  source_refs: SourceRef[];
  epistemic_status: EpistemicStatus;
}

export interface BankPosition {
  status: 'supported' | 'not_found';
  summary: string | null;
  claim_ids: Id[];
  evidence_ids: Id[];
}

export interface GraphHighlight {
  node_id: Id;
  attention: Exclude<NodeAttention, 'not_assessed'>;
  explanation: EvidenceLinkedItem;
}

export interface BusinessInsight {
  analysis_id: Id;
  company_id: Id;
  scope: Scope;
  role: Role;
  news_id: Id;
  event_summary: EvidenceLinkedItem;
  why_relevant: EvidenceLinkedItem;
  risks: EvidenceLinkedItem[];
  opportunities: EvidenceLinkedItem[];
  possible_actions: EvidenceLinkedItem[];
  claims: Claim[];
  bank_position: BankPosition;
  limitations: string[];
  graph_highlights: GraphHighlight[];
  generated_at: DateTimeString;
  llm_mode: LlmMode;
}

export interface CreateAnalysisRequest {
  company_id: Id;
  news_id: Id;
  scope: Scope;
}

export type AnalysisState =
  | 'queued'
  | 'planning'
  | 'running'
  | 'verifying'
  | 'completed'
  | 'failed';

export interface AnalysisStatus {
  analysis_id: Id;
  status: AnalysisState;
  llm_mode: LlmMode;
  /** Non-null only when status = completed. */
  insight: BusinessInsight | null;
  error: TaskError | null;
  created_at: DateTimeString;
  updated_at: DateTimeString;
}

export interface AgentTrace {
  trace_id: Id;
  analysis_id: Id;
  step_index: number;
  phase: 'planning' | 'tool_call' | 'verification' | 'revision' | 'finalization';
  tool_name: string | null;
  status: 'started' | 'succeeded' | 'failed';
  summary: string;
  source_refs: SourceRef[];
  started_at: DateTimeString;
  finished_at: DateTimeString | null;
  error_code: string | null;
}

export interface TraceResponse {
  items: AgentTrace[];
}

// ---------------------------------------------------------------- questions

export interface AskQuestionRequest {
  /** Non-empty; recommended P0 max is 2000 characters. */
  question: string;
}

export interface QuestionStatus {
  question_id: Id;
  analysis_id: Id;
  status: JobState;
  question: string;
  answer: string | null;
  claim_refs: string[];
  error: TaskError | null;
}
