import { describe, expect, it, vi } from 'vitest';
import { createApiClient, ProblemDetailError } from './http';
import { createMetaClient, ProblemExtensionsError, problemExtensions, problemIssues } from './meta';

const ISSUE = {
  code: 'FIELD_REQUIRED',
  level: 'error',
  message: '没有选模型',
  node_id: 'agent',
  path: '/config/model/model_or_route',
  params: {},
};

function json(status: number, body: unknown, headers: Record<string, string> = {}): Response {
  const type = status >= 400 ? 'application/problem+json' : 'application/json';
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'content-type': type, ...headers },
  });
}

/** extensions 是扩展成员，默认带一个问题 */
function graphInvalid(extensions: Record<string, unknown> = { issues: [ISSUE] }): Response {
  return json(400, {
    type: 'about:blank',
    title: '图里有错误',
    status: 400,
    detail: '有 1 个错误级的问题',
    instance: '/api/admin/v1/agents/a1/publish',
    code: 'GRAPH_INVALID',
    request_id: 'req-1',
    ...extensions,
  });
}

/** 同一个响应分别交给 requestWithMeta() 和 request()，返回两边抛出的错误 */
async function bothErrors(respond: () => Response) {
  const { requestWithMeta } = createMetaClient({ fetchImpl: async () => respond() });
  const { request } = createApiClient({ fetchImpl: async () => respond() });
  const meta = await requestWithMeta('/x').catch((error: unknown) => error);
  const plain = await request('/x').catch((error: unknown) => error);
  return { meta, plain };
}

describe('requestWithMeta', () => {
  it('returns the body and the ETag, sending what request() sends', async () => {
    const fetchImpl = vi.fn<typeof fetch>(async () =>
      json(200, { revision: 3 }, { etag: 'W/"r3"' }),
    );
    const { requestWithMeta } = createMetaClient({ baseUrl: '/api/', fetchImpl });

    const result = await requestWithMeta<{ revision: number }>('/admin/v1/agents/a1/draft', {
      method: 'PUT',
      body: { graph: { kind: 'chat' } },
      ifMatch: '"r2"',
      idempotencyKey: 'k1',
      query: { scope: 'publish', q: '' },
      headers: { 'X-Requested-With': '' },
    });

    expect(result).toEqual({ data: { revision: 3 }, etag: 'W/"r3"' });
    const [url, init] = fetchImpl.mock.calls[0] ?? [];
    expect(String(url)).toBe('/api/admin/v1/agents/a1/draft?scope=publish');
    expect(init?.method).toBe('PUT');
    expect(init?.credentials).toBe('include');
    expect(init?.body).toBe('{"graph":{"kind":"chat"}}');
    expect(init?.headers).toEqual({
      Accept: 'application/json, application/problem+json',
      'Content-Type': 'application/json',
      'Idempotency-Key': 'k1',
      'If-Match': '"r2"',
      'X-Requested-With': 'fetch',
    });
  });

  it('defaults to GET without a body, and leaves empty responses undefined', async () => {
    const fetchImpl = vi.fn<typeof fetch>(async () => new Response(null, { status: 202 }));
    const { requestWithMeta } = createMetaClient({ fetchImpl });

    await expect(requestWithMeta('/runs/r1/cancel')).resolves.toEqual({
      data: undefined,
      etag: undefined,
    });
    const [, init] = fetchImpl.mock.calls[0] ?? [];
    expect(init?.method).toBe('GET');
    expect(init?.body).toBeUndefined();
    expect(init?.headers).not.toHaveProperty('Content-Type');
    expect(init?.headers).not.toHaveProperty('If-Match');
  });

  it('keeps the issues of GRAPH_INVALID and parses the rest like request()', async () => {
    const { meta, plain } = await bothErrors(() => graphInvalid());

    expect(meta).toBeInstanceOf(ProblemDetailError);
    expect(meta).toBeInstanceOf(ProblemExtensionsError);
    expect((meta as ProblemDetailError).problem).toEqual((plain as ProblemDetailError).problem);
    expect((meta as ProblemDetailError).problem).toMatchObject({
      status: 400,
      code: 'GRAPH_INVALID',
      request_id: 'req-1',
    });
    expect(problemIssues(meta)).toEqual([ISSUE]);
    expect(problemExtensions(meta)).toEqual({ issues: [ISSUE] });
  });

  it('gives no issues when they are missing, null or not a list', async () => {
    for (const extensions of [{}, { issues: null }, { issues: 'oops' }]) {
      const { meta } = await bothErrors(() => graphInvalid(extensions));
      expect(problemIssues(meta)).toEqual([]);
    }
    const other = await bothErrors(() =>
      json(400, { title: '版本不支持', status: 400, code: 'DSL_VERSION_UNSUPPORTED' }),
    );
    expect(problemIssues(other.meta)).toEqual([]);
    expect(problemExtensions(other.meta)).toEqual({});
  });

  it('only reads issues from errors thrown by requestWithMeta()', async () => {
    const { plain } = await bothErrors(() => graphInvalid());
    expect(problemIssues(plain)).toEqual([]);
    expect(problemIssues(new TypeError('Failed to fetch'))).toEqual([]);
    expect(problemIssues(undefined)).toEqual([]);
  });

  it('falls back to the status when the error body is not a JSON object', async () => {
    const gateway = await bothErrors(
      () =>
        new Response('<html>Bad Gateway</html>', {
          status: 502,
          statusText: 'Bad Gateway',
          headers: { 'content-type': 'text/html' },
        }),
    );
    expect((gateway.meta as ProblemDetailError).problem).toEqual({
      type: 'about:blank',
      title: 'Bad Gateway',
      status: 502,
    });
    expect(problemExtensions(gateway.meta)).toEqual({});

    for (const body of ['{', '["GRAPH_INVALID"]']) {
      const broken = await bothErrors(
        () => new Response(body, { status: 500, headers: { 'content-type': 'application/json' } }),
      );
      expect((broken.meta as ProblemDetailError).problem).toEqual(
        (broken.plain as ProblemDetailError).problem,
      );
      expect(problemExtensions(broken.meta)).toEqual({});
    }
  });

  it('calls the 401 / 403 hooks before throwing', async () => {
    const onUnauthorized = vi.fn();
    const onForbidden = vi.fn();
    const responses = [
      json(401, { title: '请先登录', status: 401, code: 'UNAUTHENTICATED' }),
      json(403, { title: '无权访问', status: 403, code: 'FORBIDDEN' }),
    ];
    const { requestWithMeta } = createMetaClient({
      fetchImpl: async () => responses.shift() ?? json(500, {}),
      onUnauthorized,
      onForbidden,
    });

    await expect(requestWithMeta('/x')).rejects.toMatchObject({
      problem: { code: 'UNAUTHENTICATED' },
    });
    await expect(requestWithMeta('/x')).rejects.toBeInstanceOf(ProblemExtensionsError);
    expect(onUnauthorized).toHaveBeenCalledWith(expect.objectContaining({ status: 401 }));
    expect(onForbidden).toHaveBeenCalledWith(expect.objectContaining({ code: 'FORBIDDEN' }));
  });
});
