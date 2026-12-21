import { describe, expect, it, vi } from 'vitest';
import { createApiClient, type ProblemDetail, ProblemDetailError } from './http';

interface Captured {
  url: string;
  init: RequestInit | undefined;
}

function problemResponse(status: number, body: Record<string, unknown>): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'content-type': 'application/problem+json' },
  });
}

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'content-type': 'application/json' },
  });
}

/** 记录每次调用的 fetch 替身 */
function recordingFetch(respond: () => Response) {
  const calls: Captured[] = [];
  const fetchImpl: typeof fetch = async (input, init) => {
    calls.push({ url: String(input), init });
    return respond();
  };
  return { calls, fetchImpl };
}

function headersOf(call: Captured | undefined): Record<string, string> {
  return (call?.init?.headers as Record<string, string>) ?? {};
}

describe('createApiClient', () => {
  it('parses RFC 9457 problem+json responses into ProblemDetailError', async () => {
    const mockFetch: typeof fetch = async () =>
      problemResponse(403, {
        type: 'https://agent-platform.internal/problems/forbidden',
        title: '无权访问目标资源',
        status: 403,
        code: 'FORBIDDEN_RESOURCE',
      });

    const client = createApiClient({ baseUrl: '/api', fetchImpl: mockFetch });
    await expect(client.request('/admin/v1/knowledge-bases')).rejects.toMatchObject({
      name: 'ProblemDetailError',
      problem: {
        type: 'https://agent-platform.internal/problems/forbidden',
        title: '无权访问目标资源',
        status: 403,
        code: 'FORBIDDEN_RESOURCE',
      },
    } satisfies Partial<ProblemDetailError>);
  });

  it('parses request_id and normalizes null fields to undefined', async () => {
    const { fetchImpl } = recordingFetch(() =>
      problemResponse(409, {
        type: 'about:blank',
        title: '用户名已存在',
        status: 409,
        detail: null,
        instance: null,
        code: 'USERNAME_TAKEN',
        request_id: 'req-1',
      }),
    );
    const client = createApiClient({ fetchImpl });
    const error = await client.request('/x').catch((e: unknown) => e);

    expect(error).toBeInstanceOf(ProblemDetailError);
    const problem = (error as ProblemDetailError).problem;
    expect(problem.request_id).toBe('req-1');
    expect(problem.detail).toBeUndefined();
    expect(problem.instance).toBeUndefined();
    expect((error as ProblemDetailError).message).toBe('用户名已存在');
  });

  it('falls back to status text when the body is not JSON', async () => {
    const fetchImpl: typeof fetch = async () =>
      new Response('upstream down', { status: 502, statusText: 'Bad Gateway' });
    const client = createApiClient({ fetchImpl });

    await expect(client.request('/x')).rejects.toMatchObject({
      problem: { type: 'about:blank', title: 'Bad Gateway', status: 502 },
    });
  });

  it('forwards Idempotency-Key and If-Match headers on mutations', async () => {
    const { calls, fetchImpl } = recordingFetch(() => jsonResponse({ ok: true }));

    const client = createApiClient({ fetchImpl });
    const res = await client.request<{ ok: boolean }>('/api/admin/v1/agents/1', {
      method: 'PATCH',
      body: { name: 'demo' },
      idempotencyKey: 'idem-123',
      ifMatch: '"etag-v1"',
    });

    expect(res.ok).toBe(true);
    expect(headersOf(calls[0])['Idempotency-Key']).toBe('idem-123');
    expect(headersOf(calls[0])['If-Match']).toBe('"etag-v1"');
  });

  it('sends X-Requested-With: fetch and cookies on every request', async () => {
    const { calls, fetchImpl } = recordingFetch(() => jsonResponse({}));
    const client = createApiClient({ fetchImpl });

    await client.request('/auth/v1/me');
    await client.request('/auth/v1/login', { method: 'POST', body: { username: 'a' } });
    await client.request('/x', { headers: { 'X-Requested-With': '' } });

    expect(calls).toHaveLength(3);
    for (const call of calls) {
      expect(headersOf(call)['X-Requested-With']).toBe('fetch');
      expect(call.init?.credentials).toBe('include');
    }
  });

  it('appends the query option to the URL', async () => {
    const { calls, fetchImpl } = recordingFetch(() => jsonResponse({ items: [] }));
    const client = createApiClient({ baseUrl: '/api/', fetchImpl });

    await client.request('/admin/v1/iam/users', {
      query: { q: '张三', status: undefined, cursor: '', limit: 20 },
    });
    await client.request('/admin/v1/iam/users', { query: {} });

    expect(calls[0]?.url).toBe('/api/admin/v1/iam/users?q=%E5%BC%A0%E4%B8%89&limit=20');
    expect(calls[1]?.url).toBe('/api/admin/v1/iam/users');
  });

  it('returns undefined for 204 responses', async () => {
    const fetchImpl: typeof fetch = async () => new Response(null, { status: 204 });
    const client = createApiClient({ fetchImpl });

    await expect(client.request('/auth/v1/logout', { method: 'POST' })).resolves.toBeUndefined();
  });

  it('returns undefined for accepted responses without a body', async () => {
    const fetchImpl: typeof fetch = async () => new Response('', { status: 202 });
    const client = createApiClient({ fetchImpl });

    await expect(client.request('/kb/1', { method: 'DELETE' })).resolves.toBeUndefined();
  });

  it('parses accepted responses that carry a body', async () => {
    const fetchImpl: typeof fetch = async () =>
      new Response(JSON.stringify({ queued: 3 }), { status: 202 });
    const client = createApiClient({ fetchImpl });

    await expect(client.request('/kb/1/reindex', { method: 'POST' })).resolves.toEqual({
      queued: 3,
    });
  });
});

describe('createApiClient status hooks', () => {
  function clientWith(status: number, code: string) {
    const onUnauthorized = vi.fn<(problem: ProblemDetail) => void>();
    const onForbidden = vi.fn<(problem: ProblemDetail) => void>();
    const fetchImpl: typeof fetch = async () =>
      problemResponse(status, { type: 'about:blank', title: code, status, code });
    const client = createApiClient({ fetchImpl, onUnauthorized, onForbidden });
    return { client, onUnauthorized, onForbidden };
  }

  it('calls onUnauthorized on 401 and still throws', async () => {
    const { client, onUnauthorized, onForbidden } = clientWith(401, 'UNAUTHENTICATED');

    await expect(client.request('/auth/v1/me')).rejects.toBeInstanceOf(ProblemDetailError);
    expect(onUnauthorized).toHaveBeenCalledTimes(1);
    expect(onUnauthorized.mock.calls[0]?.[0]).toMatchObject({
      status: 401,
      code: 'UNAUTHENTICATED',
    });
    expect(onForbidden).not.toHaveBeenCalled();
  });

  it('calls onForbidden on 403 and still throws', async () => {
    const { client, onUnauthorized, onForbidden } = clientWith(403, 'PASSWORD_CHANGE_REQUIRED');

    await expect(client.request('/admin/v1/iam/users')).rejects.toMatchObject({
      problem: { code: 'PASSWORD_CHANGE_REQUIRED' },
    });
    expect(onForbidden).toHaveBeenCalledTimes(1);
    expect(onForbidden.mock.calls[0]?.[0]).toMatchObject({ code: 'PASSWORD_CHANGE_REQUIRED' });
    expect(onUnauthorized).not.toHaveBeenCalled();
  });

  it('does not call hooks for other errors', async () => {
    const { client, onUnauthorized, onForbidden } = clientWith(404, 'NOT_FOUND');

    await expect(client.request('/x')).rejects.toBeInstanceOf(ProblemDetailError);
    expect(onUnauthorized).not.toHaveBeenCalled();
    expect(onForbidden).not.toHaveBeenCalled();
  });

  it('calls hooks even when the body is not JSON', async () => {
    const onUnauthorized = vi.fn();
    const fetchImpl: typeof fetch = async () => new Response('', { status: 401 });
    const client = createApiClient({ fetchImpl, onUnauthorized });

    await expect(client.request('/x')).rejects.toMatchObject({ problem: { status: 401 } });
    expect(onUnauthorized).toHaveBeenCalledTimes(1);
  });
});
