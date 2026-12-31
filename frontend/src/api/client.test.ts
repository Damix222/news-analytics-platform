import { describe, expect, it, vi } from 'vitest';
import { buildUrl, createApiClient, createHttpTransport } from './client';
import { ApiError, NetworkError } from './errors';

function jsonResponse(status: number, body: unknown) {
  return new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });
}

function setup(response: Response | Error | DOMException, actorId: string | null = 'demo_cfo') {
  const fetchImpl = vi.fn<typeof fetch>(async () => {
    if (!(response instanceof Response)) throw response;
    return response;
  });
  const client = createApiClient(
    createHttpTransport({ baseUrl: 'http://backend.test', getDemoActorId: () => actorId, fetchImpl }),
  );
  return { client, fetchImpl };
}

describe('buildUrl', () => {
  it('adds /api/v1 and skips undefined/null query values', () => {
    expect(buildUrl('', '/news', { company_id: 'U_1', limit: 20, scope: undefined, ranking_as_of: null })).toBe(
      '/api/v1/news?company_id=U_1&limit=20',
    );
  });
});

describe('http transport', () => {
  it('sends GET with demo actor header and parses JSON', async () => {
    const { client, fetchImpl } = setup(jsonResponse(200, { status: 'ok' }));
    await expect(client.health()).resolves.toEqual({ status: 'ok' });
    const [url, init] = fetchImpl.mock.calls[0]!;
    expect(url).toBe('http://backend.test/api/v1/health');
    expect(init?.method).toBe('GET');
    expect((init?.headers as Record<string, string>)['X-Demo-Actor-Id']).toBe('demo_cfo');
    expect(init?.body).toBeUndefined();
  });

  it('omits the demo header when no actor is chosen', async () => {
    const { client, fetchImpl } = setup(jsonResponse(200, { status: 'ok' }), null);
    await client.health();
    expect(fetchImpl.mock.calls[0]![1]?.headers).not.toHaveProperty('X-Demo-Actor-Id');
  });

  it('encodes path params and sends JSON bodies', async () => {
    const { client, fetchImpl } = setup(jsonResponse(202, { analysis_id: 'a', status: 'queued' }));
    await client.createAnalysis({ company_id: 'U_1', news_id: 'n/1', scope: 'company' });
    const [url, init] = fetchImpl.mock.calls[0]!;
    expect(url).toBe('http://backend.test/api/v1/analyses');
    expect(init?.method).toBe('POST');
    expect(JSON.parse(init?.body as string)).toEqual({ company_id: 'U_1', news_id: 'n/1', scope: 'company' });

    const second = setup(jsonResponse(200, {}));
    await second.client.getNews('n/1');
    expect(second.fetchImpl.mock.calls[0]![0]).toBe('http://backend.test/api/v1/news/n%2F1');

    const third = setup(jsonResponse(200, {}));
    await third.client.getNewsRanking('n/1', { company_id: 'U_1' });
    expect(third.fetchImpl.mock.calls[0]![0]).toBe('http://backend.test/api/v1/news/n%2F1/ranking?company_id=U_1');
  });

  it('keeps string amounts and IDs as strings', async () => {
    const { client } = setup(
      jsonResponse(200, { items: [{ company_id: 'U_10101', revenue_amount: '16461799989' }], total: 1, limit: 20, offset: 0 }),
    );
    const page = await client.listCompanies();
    expect(typeof page.items[0]!.revenue_amount).toBe('string');
    expect(typeof page.items[0]!.company_id).toBe('string');
  });

  it('reports created=true only for 201 on news import', async () => {
    expect((await setup(jsonResponse(201, { news_id: 'n' })).client.importNews({ url: 'https://x' })).created).toBe(true);
    expect((await setup(jsonResponse(200, { news_id: 'n' })).client.importNews({ url: 'https://x' })).created).toBe(false);
  });

  it('turns the backend error envelope into ApiError', async () => {
    const { client } = setup(
      jsonResponse(403, {
        error: { code: 'company_access_denied', message: 'Нет доступа к указанной компании', details: null },
        request_id: 'req_0123456789abcdef0123456789abcdef',
      }),
    );
    const error = await client.getCompany('U_X').catch((e: unknown) => e);
    expect(error).toBeInstanceOf(ApiError);
    expect(error).toMatchObject({
      status: 403,
      code: 'company_access_denied',
      message: 'Нет доступа к указанной компании',
      details: null,
      requestId: 'req_0123456789abcdef0123456789abcdef',
    });
  });

  it('keeps validation details from 422', async () => {
    const { client } = setup(
      jsonResponse(422, {
        error: { code: 'validation_error', message: 'Некорректные входные данные', details: [{ location: 'query', message: 'Некорректные входные данные' }] },
        request_id: 'req_0123456789abcdef0123456789abcdef',
      }),
    );
    const error = (await client.listNews({ company_id: '' }).catch((e: unknown) => e)) as ApiError;
    expect(error.details).toEqual([{ location: 'query', message: 'Некорректные входные данные' }]);
  });

  it('falls back to http_<status> when the error body is not an envelope', async () => {
    const { client } = setup(new Response('<html>Server error</html>', { status: 500 }));
    const error = (await client.health().catch((e: unknown) => e)) as ApiError;
    expect(error).toBeInstanceOf(ApiError);
    expect(error.code).toBe('http_500');
    expect(error.requestId).toBeNull();
  });

  it.each([
    [502, ''],
    [503, '<html>Service Unavailable</html>'],
    [504, ''],
  ])('treats a bare %i from a proxy (backend down) as NetworkError', async (status, body) => {
    const { client } = setup(new Response(body, { status }));
    await expect(client.health()).rejects.toBeInstanceOf(NetworkError);
  });

  it('keeps a backend 503 ErrorResponse as ApiError with its code', async () => {
    const envelope = {
      error: { code: 'analysis_queue_full', message: 'Очередь анализа заполнена', details: null },
      request_id: 'req_demo_001',
    };
    const { client } = setup(new Response(JSON.stringify(envelope), { status: 503 }));
    await expect(client.health()).rejects.toMatchObject({ status: 503, code: 'analysis_queue_full' });
  });

  it('rejects a 2xx response that is not JSON', async () => {
    const { client } = setup(new Response('not json', { status: 200 }));
    await expect(client.health()).rejects.toMatchObject({ code: 'invalid_response' });
  });

  it('turns fetch failures into NetworkError', async () => {
    const { client } = setup(new TypeError('Failed to fetch'));
    await expect(client.health()).rejects.toBeInstanceOf(NetworkError);
  });

  it('passes aborts through unchanged', async () => {
    const { client } = setup(new DOMException('aborted', 'AbortError'));
    await expect(client.health()).rejects.toMatchObject({ name: 'AbortError' });
  });
});
