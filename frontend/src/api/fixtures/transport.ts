import type { ApiRequest, ApiResponse, Transport } from '../client';
import { apiErrorFromResponse } from '../errors';
import type {
  ActorContext,
  AnalysisStatus,
  CompanyProfile,
  ErrorResponse,
  NewsPage,
  QuestionStatus,
  ValidationLocation,
} from '../types';
import {
  FIXTURE_RANKING_AS_OF,
  fixtureActors,
  fixtureAnalysisInsight,
  fixtureAnalysisQueued,
  fixtureBankEvidence,
  fixtureCapabilities,
  fixtureCompanies,
  fixtureGraph,
  fixtureNews,
  fixtureRankedNews,
  fixtureTrace,
} from './data';

/**
 * In-memory stand-in for the backend, used only with VITE_API_MODE=fixtures.
 * It mimics routes, status codes and the error envelope of API v0.2 so the UI
 * can be built before the real endpoints exist. All data is synthetic.
 */
export interface FixtureTransportOptions {
  /** Same as X-Demo-Actor-Id: `demo_ceo` or `demo_cfo`. Missing/unknown → 401, like the backend. */
  getDemoActorId?: () => string | null;
  /** Artificial latency so loading states are visible. */
  delayMs?: number;
  now?: () => Date;
}

const STATIC_ROUTES = new Set(['POST /news/import', 'POST /news/refresh']);

let requestCounter = 0;

function fail(status: number, code: string, message: string, location?: ValidationLocation): never {
  requestCounter += 1;
  const body: ErrorResponse = {
    error: {
      code,
      message,
      details: location ? [{ location, message: 'Некорректные входные данные' }] : null,
    },
    request_id: `req_${requestCounter.toString(16).padStart(32, '0')}`,
  };
  throw apiErrorFromResponse(status, body);
}

const ok = <T>(data: T, status = 200): ApiResponse<T> => ({ status, data });

function intParam(value: unknown, fallback: number, max: number, min = 0): number {
  if (value === undefined || value === null) return fallback;
  const n = Number(value);
  if (!Number.isInteger(n) || n < min || n > max) fail(422, 'validation_error', 'Некорректные входные данные', 'query');
  return n;
}

function requireCompanyScope(scope: unknown) {
  if (scope === undefined || scope === null || scope === 'company') return;
  if (scope === 'group') fail(409, 'group_analysis_not_enabled', 'Групповой анализ будет доступен позже');
  fail(422, 'validation_error', 'Некорректные входные данные', 'query');
}

function accessibleCompany(actor: ActorContext, companyId: string): CompanyProfile {
  if (!actor.allowed_company_ids.includes(companyId)) {
    fail(403, 'company_access_denied', 'Нет доступа к указанной компании');
  }
  const company = fixtureCompanies.find((c) => c.company_id === companyId);
  if (!company) fail(404, 'http_404', 'Ресурс не найден');
  return company;
}

export function createFixtureTransport({
  getDemoActorId = () => null,
  delayMs = 0,
  now = () => new Date(),
}: FixtureTransportOptions = {}): Transport {
  const analyses = new Map<string, AnalysisStatus>();
  const questions = new Map<string, QuestionStatus>();
  // Request params of each analysis, to build its result on the next GET.
  const pending = new Map<string, { actorId: string; companyId: string; newsId: string }>();
  let seq = 0;

  function route({ method, path, query = {}, body }: ApiRequest): ApiResponse {
    const actorId = getDemoActorId();
    const actor = fixtureActors.find((a) => a.actor_id === actorId) ?? null;
    const parts = path.split('/').filter(Boolean).map(decodeURIComponent);
    const at = now().toISOString();
    const literal = `${method} /${parts.join('/')}`;
    // `/news/import` is a static route, `/news/news_1` is a parametrized one.
    // `/bank/evidence/{id}` has two literal segments, so ids are not at odd positions there.
    const key = STATIC_ROUTES.has(literal)
      ? literal
      : parts[0] === 'bank'
        ? `${method} /${parts.map((p, i) => (i === 2 ? ':id' : p)).join('/')}`
        : `${method} /${parts.map((p, i) => (i % 2 === 1 ? ':id' : p)).join('/')}`;

    if (key === 'GET /health') return ok({ status: 'ok' });
    // No automatic actor choice: without a known demo actor the UI must ask for a role.
    if (!actor) fail(401, 'http_401', 'Не определён пользовательский контекст', 'header');

    switch (key) {
      case 'GET /me':
        return ok(actor);
      // Fixtures never call a model, so the shared fixture says mock.
      case 'GET /capabilities':
        return ok(fixtureCapabilities);

      case 'GET /companies': {
        const limit = intParam(query.limit, 20, 100, 1);
        const offset = intParam(query.offset, 0, Number.MAX_SAFE_INTEGER);
        // Backend default is large_only=true (CompaniesQuery).
        const largeOnly = String(query.large_only ?? 'true') === 'true';
        const visible = fixtureCompanies.filter(
          (c) => actor.allowed_company_ids.includes(c.company_id) && (!largeOnly || c.is_large_business === true),
        );
        return ok({ items: visible.slice(offset, offset + limit), total: visible.length, limit, offset });
      }
      case 'GET /companies/:id':
        return ok(accessibleCompany(actor, parts[1]!));
      case 'GET /companies/:id/graph': {
        requireCompanyScope(query.scope);
        intParam(query.limit, 10, 100, 1);
        const company = accessibleCompany(actor, parts[1]!);
        if (query.analysis_id) fail(409, 'http_409', 'Конфликт состояния');
        return ok(fixtureGraph(company));
      }

      case 'GET /news': {
        if (typeof query.company_id !== 'string' || !query.company_id) {
          fail(422, 'validation_error', 'Некорректные входные данные', 'query');
        }
        requireCompanyScope(query.scope);
        const company = accessibleCompany(actor, query.company_id);
        const limit = intParam(query.limit, 20, 100, 1);
        const offset = intParam(query.offset, 0, Number.MAX_SAFE_INTEGER);
        const all = fixtureRankedNews(company, actor.role);
        const page: NewsPage = {
          items: all.slice(offset, offset + limit),
          total: all.length,
          limit,
          offset,
          ranking_as_of: typeof query.ranking_as_of === 'string' ? query.ranking_as_of : FIXTURE_RANKING_AS_OF,
          ranking_version: 'ranker_v1',
        };
        return ok(page);
      }
      case 'GET /news/:id/ranking': {
        if (typeof query.company_id !== 'string' || !query.company_id) {
          fail(422, 'validation_error', 'Некорректные входные данные', 'query');
        }
        requireCompanyScope(query.scope);
        const company = accessibleCompany(actor, query.company_id);
        const row = fixtureRankedNews(company, actor.role).find((r) => r.news.news_id === parts[1]);
        if (!row) fail(404, 'http_404', 'Ресурс не найден');
        return ok(row);
      }
      case 'GET /news/:id': {
        const item = fixtureNews.find((n) => n.news_id === parts[1]);
        if (!item) fail(404, 'http_404', 'Ресурс не найден');
        return ok(item);
      }
      case 'POST /news/import':
        // Fixtures never fetch the internet and never invent an article for a URL.
        return fail(502, 'http_502', 'Импорт по URL недоступен в режиме синтетических фикстур');
      case 'POST /news/refresh':
        return ok({ job_id: 'job_demo_001', status: 'queued' }, 202);
      case 'GET /jobs/:id':
        if (parts[1] !== 'job_demo_001') fail(404, 'http_404', 'Ресурс не найден');
        return ok({ job_id: 'job_demo_001', status: 'completed', result: { imported: 0, duplicates: 0, failed: 0 }, error: null });

      case 'POST /analyses': {
        const req = (body ?? {}) as Partial<Record<'company_id' | 'news_id' | 'scope', unknown>>;
        if (typeof req.company_id !== 'string' || typeof req.news_id !== 'string') {
          fail(422, 'validation_error', 'Некорректные входные данные', 'body');
        }
        requireCompanyScope(req.scope);
        accessibleCompany(actor, req.company_id);
        if (!fixtureNews.some((n) => n.news_id === req.news_id)) fail(404, 'http_404', 'Ресурс не найден');
        seq += 1;
        const status: AnalysisStatus = {
          ...fixtureAnalysisQueued,
          analysis_id: `analysis_demo_${String(seq).padStart(3, '0')}`,
          created_at: at,
          updated_at: at,
        };
        analyses.set(status.analysis_id, status);
        pending.set(status.analysis_id, { actorId: actor.actor_id, companyId: req.company_id, newsId: req.news_id });
        return ok(status, 202);
      }
      case 'GET /analyses/:id':
        return ok(completeAnalysis(actor, parts[1]!, at));
      case 'GET /analyses/:id/trace': {
        const analysis = completeAnalysis(actor, parts[1]!, at);
        return ok({ items: fixtureTrace(analysis.analysis_id, analysis.insight!.company_id, analysis.created_at) });
      }
      case 'POST /analyses/:id/questions': {
        const analysis = completeAnalysis(actor, parts[1]!, at);
        const question = (body as { question?: unknown } | undefined)?.question;
        if (typeof question !== 'string' || !question.trim() || question.length > 2000) {
          fail(422, 'validation_error', 'Некорректные входные данные', 'body');
        }
        seq += 1;
        const status: QuestionStatus = {
          question_id: `question_demo_${String(seq).padStart(3, '0')}`,
          analysis_id: analysis.analysis_id,
          status: 'queued',
          question,
          answer: null,
          claim_refs: [],
          error: null,
        };
        questions.set(status.question_id, status);
        return ok(status, 202);
      }
      case 'GET /analyses/:id/questions/:id': {
        completeAnalysis(actor, parts[1]!, at);
        const stored = questions.get(parts[3]!);
        if (!stored || stored.analysis_id !== parts[1]) fail(404, 'http_404', 'Ресурс не найден');
        const done: QuestionStatus = {
          ...stored,
          status: 'completed',
          // Same shape as a backend answer: references are [n] positions in claim_refs.
          answer: 'Синтетический ответ фикстуры, настоящий AI не вызывался. Так выглядит ссылка на утверждение анализа [1].',
          claim_refs: ['claim_demo_news'],
        };
        questions.set(done.question_id, done);
        return ok(done);
      }
      case 'GET /bank/evidence/:id': {
        // Only the shared synthetic fragment exists; no bank evidence is invented.
        const evidence = fixtureBankEvidence.find((e) => e.evidence_id === parts[2]);
        if (!evidence) fail(404, 'http_404', 'Ресурс не найден');
        return ok(evidence);
      }
      default:
        return fail(404, 'http_404', 'Ресурс не найден');
    }
  }

  /** Fixtures move an analysis queued → completed on the first GET after creation. */
  function completeAnalysis(actor: ActorContext, analysisId: string, at: string): AnalysisStatus {
    const stored = analyses.get(analysisId);
    const params = pending.get(analysisId);
    // Another actor's analysis is indistinguishable from a missing one.
    if (!stored || !params || params.actorId !== actor.actor_id) fail(404, 'http_404', 'Ресурс не найден');
    if (stored.status === 'completed') return stored;
    const company = accessibleCompany(actor, params.companyId);
    const done: AnalysisStatus = {
      ...stored,
      status: 'completed',
      insight: fixtureAnalysisInsight(analysisId, company, actor.role, params.newsId, at),
      updated_at: at,
    };
    analyses.set(analysisId, done);
    return done;
  }

  return async (request) => {
    if (delayMs > 0) await new Promise((resolve) => setTimeout(resolve, delayMs));
    request.signal?.throwIfAborted();
    // Deep copy so UI code cannot mutate the shared fixtures.
    const response = route(request);
    return { status: response.status, data: structuredClone(response.data) };
  };
}
