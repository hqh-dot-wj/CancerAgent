import { ProblemDetailError } from '@agent-platform/api-client';
import type { SessionMe } from '@agent-platform/auth';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { authApi } from './auth';
import { bindAuthStatusHandlers } from './client';

const me: SessionMe = {
  user: { id: 'u1', username: 'alice', display_name: 'Alice', email: 'alice@example.com' },
  permissions: ['iam.user.read'],
  is_super_admin: false,
  must_change_password: true,
  password_policy: { min_length: 15, max_length: 128 },
};

function json(status: number, body: unknown): Response {
  const type = status >= 400 ? 'application/problem+json' : 'application/json';
  return new Response(JSON.stringify(body), { status, headers: { 'content-type': type } });
}

function problem(status: number, code: string): Response {
  return json(status, { type: 'about:blank', title: code, status, code });
}

function stubFetch(...responses: Response[]) {
  const fetchMock = vi.fn<typeof fetch>();
  for (const response of responses) {
    fetchMock.mockResolvedValueOnce(response);
  }
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

function callOf(fetchMock: ReturnType<typeof stubFetch>, index = 0) {
  const [url, init] = fetchMock.mock.calls[index] ?? [];
  return {
    url: String(url),
    init: init ?? {},
    headers: (init?.headers ?? {}) as Record<string, string>,
  };
}

describe('authApi', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    bindAuthStatusHandlers(undefined);
  });

  it('logs in under /api/auth/v1 with cookies and the CSRF header', async () => {
    const fetchMock = stubFetch(json(200, me));

    await expect(authApi.login({ username: 'alice', password: 'pw' })).resolves.toEqual(me);
    const { url, init, headers } = callOf(fetchMock);
    expect(url).toBe('/api/auth/v1/login');
    expect(init.method).toBe('POST');
    expect(init.credentials).toBe('include');
    expect(headers['X-Requested-With']).toBe('fetch');
    expect(JSON.parse(String(init.body))).toEqual({ username: 'alice', password: 'pw' });
  });

  it('me() returns the session or null when signed out', async () => {
    stubFetch(json(200, me), problem(401, 'UNAUTHENTICATED'));
    await expect(authApi.me()).resolves.toEqual(me);
    await expect(authApi.me()).resolves.toBeNull();
  });

  it('me() rethrows other errors', async () => {
    stubFetch(problem(503, 'IAM_UNINITIALIZED'));
    await expect(authApi.me()).rejects.toBeInstanceOf(ProblemDetailError);
  });

  it('posts password changes and logout', async () => {
    const fetchMock = stubFetch(
      new Response(null, { status: 204 }),
      new Response(null, { status: 204 }),
    );

    await authApi.changePassword({ current_password: 'old', new_password: 'new' });
    await authApi.logout();
    expect(callOf(fetchMock, 0).url).toBe('/api/auth/v1/password');
    expect(JSON.parse(String(callOf(fetchMock, 0).init.body))).toEqual({
      current_password: 'old',
      new_password: 'new',
    });
    expect(callOf(fetchMock, 1).url).toBe('/api/auth/v1/logout');
    expect(callOf(fetchMock, 1).init.method).toBe('POST');
  });

  it('forwards 401 and 403 to the bound handlers', async () => {
    const onUnauthorized = vi.fn();
    const onForbidden = vi.fn();
    bindAuthStatusHandlers({ onUnauthorized, onForbidden });
    stubFetch(problem(401, 'INVALID_CREDENTIALS'), problem(403, 'PASSWORD_CHANGE_REQUIRED'));

    await expect(authApi.login({ username: 'a', password: 'b' })).rejects.toMatchObject({
      problem: { code: 'INVALID_CREDENTIALS' },
    });
    await expect(
      authApi.changePassword({ current_password: 'a', new_password: 'b' }),
    ).rejects.toThrow();
    expect(onUnauthorized).toHaveBeenCalledWith(
      expect.objectContaining({ code: 'INVALID_CREDENTIALS' }),
    );
    expect(onForbidden).toHaveBeenCalledWith(
      expect.objectContaining({ code: 'PASSWORD_CHANGE_REQUIRED' }),
    );
  });
});
