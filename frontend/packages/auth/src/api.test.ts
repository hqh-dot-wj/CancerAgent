import { createApiClient, ProblemDetailError } from '@agent-platform/api-client';
import { describe, expect, it, vi } from 'vitest';
import { AUTH_API_PREFIX, createSessionApi } from './api';
import { makeMe } from './test-utils';

function json(status: number, body: unknown): Response {
  const type = status >= 400 ? 'application/problem+json' : 'application/json';
  return new Response(JSON.stringify(body), { status, headers: { 'content-type': type } });
}

function problem(status: number, code: string): Response {
  return json(status, { type: 'about:blank', title: code, status, code });
}

function setup(...responses: Response[]) {
  const fetchImpl = vi.fn<typeof fetch>();
  for (const response of responses) {
    fetchImpl.mockResolvedValueOnce(response);
  }
  const sessionApi = createSessionApi(createApiClient({ baseUrl: '/api', fetchImpl }));
  const call = (index: number) => {
    const [url, init] = fetchImpl.mock.calls[index] ?? [];
    return { url: String(url), method: init?.method, body: init?.body };
  };
  return { sessionApi, call };
}

describe('createSessionApi', () => {
  it('uses /auth/v1 under the client base URL', async () => {
    const me = makeMe();
    const { sessionApi, call } = setup(json(200, me), json(200, me));

    await expect(sessionApi.me()).resolves.toEqual(me);
    await sessionApi.login({ username: 'alice', password: 'pw' });
    expect(AUTH_API_PREFIX).toBe('/auth/v1');
    expect(call(0)).toMatchObject({ url: '/api/auth/v1/me', method: 'GET' });
    expect(call(1)).toMatchObject({ url: '/api/auth/v1/login', method: 'POST' });
    expect(JSON.parse(String(call(1).body))).toEqual({ username: 'alice', password: 'pw' });
  });

  it('me() returns null when signed out and rethrows other errors', async () => {
    const { sessionApi } = setup(
      problem(401, 'UNAUTHENTICATED'),
      problem(503, 'IAM_UNINITIALIZED'),
    );
    await expect(sessionApi.me()).resolves.toBeNull();
    await expect(sessionApi.me()).rejects.toBeInstanceOf(ProblemDetailError);
  });

  it('does not swallow 401 from login', async () => {
    const { sessionApi } = setup(problem(401, 'INVALID_CREDENTIALS'));
    await expect(sessionApi.login({ username: 'a', password: 'b' })).rejects.toMatchObject({
      problem: { code: 'INVALID_CREDENTIALS' },
    });
  });

  it('posts logout and password changes (204)', async () => {
    const { sessionApi, call } = setup(
      new Response(null, { status: 204 }),
      new Response(null, { status: 204 }),
    );
    await sessionApi.changePassword({ current_password: 'old', new_password: 'new' });
    await sessionApi.logout();
    expect(call(0)).toMatchObject({ url: '/api/auth/v1/password', method: 'POST' });
    expect(JSON.parse(String(call(0).body))).toEqual({
      current_password: 'old',
      new_password: 'new',
    });
    expect(call(1)).toMatchObject({ url: '/api/auth/v1/logout', method: 'POST' });
  });

  it('accepts a custom prefix', async () => {
    const fetchImpl = vi.fn<typeof fetch>(async () => json(200, makeMe()));
    await createSessionApi(createApiClient({ fetchImpl }), '/x/v2').me();
    expect(String(fetchImpl.mock.calls[0]?.[0])).toBe('/x/v2/me');
  });
});
