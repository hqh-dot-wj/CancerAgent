import { ProblemDetailError } from '@agent-platform/api-client';
import { afterEach, describe, expect, it, vi } from 'vitest';
import {
  createUser,
  deleteUser,
  disableUser,
  enableUser,
  getUser,
  listUserSessions,
  listUsers,
  resetUserPassword,
  revokeUserSession,
  revokeUserSessions,
  setUserRoles,
  unlockUser,
  updateUser,
  type UserOut,
} from './users';

const user: UserOut = {
  id: 'u1',
  username: 'alice',
  display_name: '爱丽丝',
  email: null,
  status: 'active',
  locked: false,
  must_change_password: true,
  is_super_admin: false,
  last_login_at: null,
  created_at: '2026-12-20T08:00:00Z',
  groups: [],
  roles: [],
};

function json(status: number, body: unknown): Response {
  const type = status >= 400 ? 'application/problem+json' : 'application/json';
  return new Response(JSON.stringify(body), { status, headers: { 'content-type': type } });
}

function noContent(): Response {
  return new Response(null, { status: 204 });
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
    method: init?.method,
    body: init?.body ? JSON.parse(String(init.body)) : undefined,
  };
}

describe('users api', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('lists users with the filters as query parameters', async () => {
    const fetchMock = stubFetch(
      json(200, {
        items: [user],
        next_cursor: 'c2',
        has_more: true,
        total: 31,
        total_capped: false,
      }),
    );

    const page = await listUsers({ q: '爱', status: 'active', group_id: 'g1', cursor: 'c1' });
    expect(page).toEqual({
      items: [user],
      next_cursor: 'c2',
      has_more: true,
      total: 31,
      total_capped: false,
    });
    const { url, method } = callOf(fetchMock);
    expect(method).toBe('GET');
    expect(url).toBe('/api/admin/v1/iam/users?q=%E7%88%B1&status=active&group_id=g1&cursor=c1');
  });

  it('fills in a missing total and cursor so the table always gets numbers', async () => {
    stubFetch(json(200, { items: [user], has_more: false, total_capped: false }));
    await expect(listUsers()).resolves.toMatchObject({ next_cursor: null, total: 1 });
  });

  it('reads, creates and updates users', async () => {
    const created = { user, initial_password: 'abcd-efgh-jkmn-pqrs' };
    const fetchMock = stubFetch(json(200, user), json(201, created), json(200, user));

    await expect(getUser('u/1')).resolves.toEqual(user);
    await expect(
      createUser({ username: 'alice', display_name: '爱丽丝', email: null, group_ids: ['g1'] }),
    ).resolves.toEqual(created);
    await updateUser('u1', { email: null });

    expect(callOf(fetchMock, 0).url).toBe('/api/admin/v1/iam/users/u%2F1');
    expect(callOf(fetchMock, 1)).toEqual({
      url: '/api/admin/v1/iam/users',
      method: 'POST',
      body: { username: 'alice', display_name: '爱丽丝', email: null, group_ids: ['g1'] },
    });
    expect(callOf(fetchMock, 2)).toEqual({
      url: '/api/admin/v1/iam/users/u1',
      method: 'PATCH',
      body: { email: null },
    });
  });

  it('posts the status changes and the password reset', async () => {
    const fetchMock = stubFetch(
      json(200, user),
      json(200, user),
      json(200, user),
      json(200, { initial_password: 'new-pass' }),
    );

    await disableUser('u1');
    await enableUser('u1');
    await unlockUser('u1');
    await expect(resetUserPassword('u1')).resolves.toEqual({ initial_password: 'new-pass' });

    const calls = [0, 1, 2, 3].map((index) => callOf(fetchMock, index));
    expect(calls.map((call) => call.method)).toEqual(['POST', 'POST', 'POST', 'POST']);
    expect(calls.map((call) => call.url)).toEqual([
      '/api/admin/v1/iam/users/u1/disable',
      '/api/admin/v1/iam/users/u1/enable',
      '/api/admin/v1/iam/users/u1/unlock',
      '/api/admin/v1/iam/users/u1/reset-password',
    ]);
  });

  it('deletes with an optional transfer target', async () => {
    const fetchMock = stubFetch(noContent(), noContent());

    await deleteUser('u1');
    await deleteUser('u1', 'u2');
    expect(callOf(fetchMock, 0)).toMatchObject({
      url: '/api/admin/v1/iam/users/u1',
      method: 'DELETE',
    });
    expect(callOf(fetchMock, 1).url).toBe('/api/admin/v1/iam/users/u1?transfer_to=u2');
  });

  it('surfaces TRANSFER_REQUIRED with the backend detail', async () => {
    const detail = '名下还有 3 个资源（知识库 2、智能体 1），需要转移给其他用户后才能删除';
    stubFetch(
      json(409, {
        type: 'about:blank',
        title: '名下还有资源，请先指定转移对象',
        status: 409,
        code: 'TRANSFER_REQUIRED',
        detail,
      }),
    );

    const failure = await deleteUser('u1').catch((error: unknown) => error);
    expect(failure).toBeInstanceOf(ProblemDetailError);
    expect((failure as ProblemDetailError).problem).toMatchObject({
      code: 'TRANSFER_REQUIRED',
      detail,
    });
  });

  it('lists and revokes sessions', async () => {
    const session = {
      session_id: 'abc',
      created_at: '2026-12-20T08:00:00Z',
      last_seen_at: '2026-12-20T09:00:00Z',
      ip: '10.0.0.1',
      user_agent: null,
      current: false,
    };
    const fetchMock = stubFetch(json(200, [session]), noContent(), noContent());

    await expect(listUserSessions('u1')).resolves.toEqual([session]);
    await revokeUserSession('u1', 'a/b');
    await revokeUserSessions('u1');

    expect(callOf(fetchMock, 0).url).toBe('/api/admin/v1/iam/users/u1/sessions');
    expect(callOf(fetchMock, 1)).toMatchObject({
      url: '/api/admin/v1/iam/users/u1/sessions/a%2Fb',
      method: 'DELETE',
    });
    expect(callOf(fetchMock, 2)).toMatchObject({
      url: '/api/admin/v1/iam/users/u1/sessions',
      method: 'DELETE',
    });
  });

  it('replaces the directly bound roles and returns them', async () => {
    const roles = [{ id: 'role_admin', name: '管理员', is_system: false }];
    const fetchMock = stubFetch(json(200, { roles }));

    await expect(setUserRoles('u1', ['role_admin'])).resolves.toEqual(roles);
    expect(callOf(fetchMock)).toEqual({
      url: '/api/admin/v1/iam/users/u1/roles',
      method: 'PUT',
      body: { role_ids: ['role_admin'] },
    });
  });
});
