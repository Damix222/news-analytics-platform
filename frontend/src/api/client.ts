import { ApiError, NetworkError, apiErrorFromResponse, isErrorResponse } from './errors';
import type {
  ActorContext,
  Capabilities,
  AnalysisStatus,
  AskQuestionRequest,
  BankEvidence,
  CompanyProfile,
  CreateAnalysisRequest,
  GraphResponse,
  HealthResponse,
  Id,
  ImportNewsRequest,
  JobAccepted,
  JobStatus,
  NewsItem,
  NewsPage,
  Page,
  QuestionStatus,
  RankedNews,
  RefreshNewsRequest,
  Scope,
  TraceResponse,
} from './types';

export const API_PREFIX = '/api/v1';

export type QueryValue = string | number | boolean | null | undefined;

export interface ApiRequest {
  method: 'GET' | 'POST';
  /** Path after `/api/v1`, starting with `/`. */
  path: string;
  query?: Record<string, QueryValue>;
  body?: unknown;
  signal?: AbortSignal;
}

export interface ApiResponse<T = unknown> {
  status: number;
  data: T;
}

/** Moves one request to the backend (HTTP) or to the synthetic fixtures. */
export type Transport = (request: ApiRequest) => Promise<ApiResponse>;

export function buildUrl(baseUrl: string, path: string, query?: Record<string, QueryValue>): string {
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(query ?? {})) {
    // undefined/null = "not sent": let the backend apply its defaults.
    if (value !== undefined && value !== null) params.append(key, String(value));
  }
  const search = params.toString();
  return `${baseUrl}${API_PREFIX}${path}${search ? `?${search}` : ''}`;
}

const GATEWAY_STATUSES = new Set([502, 503, 504]);

export interface HttpTransportOptions {
  baseUrl: string;
  /** Read on every request, so switching the demo actor needs no new client. */
  getDemoActorId?: () => string | null;
  fetchImpl?: typeof fetch;
}

export function createHttpTransport({ baseUrl, getDemoActorId, fetchImpl }: HttpTransportOptions): Transport {
  const doFetch = fetchImpl ?? ((input, init) => fetch(input, init));

  return async ({ method, path, query, body, signal }) => {
    const headers: Record<string, string> = { Accept: 'application/json' };
    if (body !== undefined) headers['Content-Type'] = 'application/json';
    const demoActorId = getDemoActorId?.();
    if (demoActorId) headers['X-Demo-Actor-Id'] = demoActorId;

    let response: Response;
    try {
      response = await doFetch(buildUrl(baseUrl, path, query), {
        method,
        headers,
        body: body === undefined ? undefined : JSON.stringify(body),
        signal,
      });
    } catch (cause) {
      // An abort is the caller's decision, not a network failure.
      if ((cause as { name?: unknown } | null)?.name === 'AbortError') throw cause;
      throw new NetworkError(undefined, { cause });
    }

    const text = await response.text();
    let data: unknown = null;
    if (text) {
      try {
        data = JSON.parse(text);
      } catch {
        if (response.ok) {
          // Frontend-local code: the backend never sends it.
          throw new ApiError({
            status: response.status,
            code: 'invalid_response',
            message: 'Сервер вернул ответ в неожиданном формате',
          });
        }
      }
    }

    // The backend always answers with an ErrorResponse; a bare 502/503/504 comes from a proxy
    // or gateway in front of it (e.g. the Vite dev proxy while backend is down).
    if (GATEWAY_STATUSES.has(response.status) && !isErrorResponse(data)) {
      throw new NetworkError(undefined, { cause: new Error(`HTTP ${response.status} без ErrorResponse`) });
    }
    if (!response.ok) throw apiErrorFromResponse(response.status, data);
    return { status: response.status, data };
  };
}

const seg = (value: Id) => encodeURIComponent(value);

export interface PageParams {
  limit?: number;
  offset?: number;
}

export function createApiClient(transport: Transport) {
  async function call<T>(request: ApiRequest): Promise<T> {
    return (await transport(request)).data as T;
  }

  return {
    health: (signal?: AbortSignal) => call<HealthResponse>({ method: 'GET', path: '/health', signal }),

    getMe: (signal?: AbortSignal) => call<ActorContext>({ method: 'GET', path: '/me', signal }),
    getCapabilities: (signal?: AbortSignal) =>
      call<Capabilities>({ method: 'GET', path: '/capabilities', signal }),

    listCompanies: (params: PageParams & { large_only?: boolean } = {}, signal?: AbortSignal) =>
      call<Page<CompanyProfile>>({ method: 'GET', path: '/companies', query: { ...params }, signal }),

    getCompany: (companyId: Id, signal?: AbortSignal) =>
      call<CompanyProfile>({ method: 'GET', path: `/companies/${seg(companyId)}`, signal }),

    getCompanyGraph: (
      companyId: Id,
      params: { scope?: Scope; limit?: number; analysis_id?: Id } = {},
      signal?: AbortSignal,
    ) =>
      call<GraphResponse>({
        method: 'GET',
        path: `/companies/${seg(companyId)}/graph`,
        query: { ...params },
        signal,
      }),

    /** Pass `ranking_as_of` from the first page when requesting the next ones. */
    listNews: (
      params: PageParams & { company_id: Id; scope?: Scope; ranking_as_of?: string },
      signal?: AbortSignal,
    ) => call<NewsPage>({ method: 'GET', path: '/news', query: { ...params }, signal }),

    getNews: (newsId: Id, signal?: AbortSignal) =>
      call<NewsItem>({ method: 'GET', path: `/news/${seg(newsId)}`, signal }),

    /** The GET /news row of one article for the server role; 404 when it is not in the feed. */
    getNewsRanking: (
      newsId: Id,
      params: { company_id: Id; scope?: Scope; ranking_as_of?: string },
      signal?: AbortSignal,
    ) =>
      call<RankedNews>({ method: 'GET', path: `/news/${seg(newsId)}/ranking`, query: { ...params }, signal }),

    /** 201 = new article, 200 = already imported. */
    importNews: async (body: ImportNewsRequest, signal?: AbortSignal) => {
      const response = await transport({ method: 'POST', path: '/news/import', body, signal });
      return { item: response.data as NewsItem, created: response.status === 201 };
    },

    refreshNews: (body: RefreshNewsRequest = { source_ids: null }, signal?: AbortSignal) =>
      call<JobAccepted>({ method: 'POST', path: '/news/refresh', body, signal }),

    getJob: (jobId: Id, signal?: AbortSignal) =>
      call<JobStatus>({ method: 'GET', path: `/jobs/${seg(jobId)}`, signal }),

    /** 202 means the job was accepted, not that an insight is ready. */
    createAnalysis: (body: CreateAnalysisRequest, signal?: AbortSignal) =>
      call<AnalysisStatus>({ method: 'POST', path: '/analyses', body, signal }),

    getAnalysis: (analysisId: Id, signal?: AbortSignal) =>
      call<AnalysisStatus>({ method: 'GET', path: `/analyses/${seg(analysisId)}`, signal }),

    getAnalysisTrace: (analysisId: Id, signal?: AbortSignal) =>
      call<TraceResponse>({ method: 'GET', path: `/analyses/${seg(analysisId)}/trace`, signal }),

    askQuestion: (analysisId: Id, body: AskQuestionRequest, signal?: AbortSignal) =>
      call<QuestionStatus>({ method: 'POST', path: `/analyses/${seg(analysisId)}/questions`, body, signal }),

    getQuestion: (analysisId: Id, questionId: Id, signal?: AbortSignal) =>
      call<QuestionStatus>({
        method: 'GET',
        path: `/analyses/${seg(analysisId)}/questions/${seg(questionId)}`,
        signal,
      }),

    getBankEvidence: (evidenceId: Id, signal?: AbortSignal) =>
      call<BankEvidence>({ method: 'GET', path: `/bank/evidence/${seg(evidenceId)}`, signal }),
  };
}

export type ApiClient = ReturnType<typeof createApiClient>;
