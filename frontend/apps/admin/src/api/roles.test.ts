import { afterEach, describe, expect, it, vi } from 'vitest';
import {
  addRoleBinding,
  createRole,
  deleteRole,
  listPermissions,
  listRoleBindings,
  listRoles,
  removeRoleBinding,
  type RoleOut,
  updateRole,
} from './roles';

const builder: RoleOut = {
  id: 'r1',
  name: '搭建者',
  description: '',
  is_system: false,
  permissions: ['agent.create'],
  group_bindable: true,
  user_count: 0,
  group_count: 0,
  created_at: '2026-12-20T00:00:00Z',
  updated_at: '2026-12-20T00:00:00Z',
};

function respond(status: number, body?: unknown): Response {
  if (body === undefined) {
    return new Response(null, { status });
  }
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'content-type': 'application/json' },
  });
}

/** 每次调用都给一个新的 Response（响应体只能读一次） */
function stubFetch(status: number, body?: unknown) {
  const fetchMock = vi.fn<typeof fetch>(async () => respond(status, body));
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

function lastCall(fetchMock: ReturnType<typeof stubFetch>) {
  const [url, init] = fetchMock.mock.calls.at(-1) ?? [];
  return {
    url: String(url),
    method: init?.method,
    body: init?.body === undefined ? undefined : JSON.parse(String(init.body)),
  };
}

describe('roles api', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('lists roles and the permission catalog', async () => {
    const fetchMock = stubFetch(200, [builder]);
    await expect(listRoles()).resolves.toEqual([builder]);
    expect(lastCall(fetchMock)).toMatchObject({ url: '/api/admin/v1/iam/roles', method: 'GET' });

    const catalogFetch = stubFetch(200, []);
    await listPermissions();
    expect(lastCall(catalogFetch)).toMatchObject({ url: '/api/admin/v1/iam/permissions' });
  });

  it('creates, patches and deletes a role', async () => {
    const fetchMock = stubFetch(201, builder);
    await createRole({ name: '搭建者', description: '', permissions: [] });
    expect(lastCall(fetchMock)).toEqual({
      url: '/api/admin/v1/iam/roles',
      method: 'POST',
      body: { name: '搭建者', description: '', permissions: [] },
    });

    await updateRole('r1', { permissions: ['agent.create', 'tool.read'] });
    expect(lastCall(fetchMock)).toEqual({
      url: '/api/admin/v1/iam/roles/r1',
      method: 'PATCH',
      body: { permissions: ['agent.create', 'tool.read'] },
    });

    fetchMock.mockImplementation(async () => respond(204));
    await deleteRole('r1');
    expect(lastCall(fetchMock)).toMatchObject({
      url: '/api/admin/v1/iam/roles/r1',
      method: 'DELETE',
    });
  });

  it('lists, adds and removes bindings', async () => {
    const fetchMock = stubFetch(200, []);
    await listRoleBindings('r1');
    expect(lastCall(fetchMock)).toMatchObject({
      url: '/api/admin/v1/iam/roles/r1/bindings',
      method: 'GET',
    });

    fetchMock.mockImplementation(async () => respond(204));
    await addRoleBinding('r1', { subject_type: 'group', subject_id: 'g1' });
    expect(lastCall(fetchMock)).toEqual({
      url: '/api/admin/v1/iam/roles/r1/bindings',
      method: 'POST',
      body: { subject_type: 'group', subject_id: 'g1' },
    });

    await removeRoleBinding('r1', { subject_type: 'user', subject_id: 'u 1' });
    expect(lastCall(fetchMock)).toMatchObject({
      url: '/api/admin/v1/iam/roles/r1/bindings/user/u%201',
      method: 'DELETE',
    });
  });
});
