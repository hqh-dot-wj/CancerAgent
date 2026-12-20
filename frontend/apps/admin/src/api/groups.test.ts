import { afterEach, describe, expect, it, vi } from 'vitest';
import {
  addGroupMembers,
  createGroup,
  deleteGroup,
  type GroupOut,
  listGroupMembers,
  listGroups,
  removeGroupMember,
  updateGroup,
} from './groups';

const platform: GroupOut = {
  id: 'g1',
  name: '平台部',
  parent_id: null,
  sort_order: 0,
  member_count: 0,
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

describe('groups api', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('lists all groups', async () => {
    const fetchMock = stubFetch(200, [platform]);
    await expect(listGroups()).resolves.toEqual([platform]);
    expect(lastCall(fetchMock)).toMatchObject({ url: '/api/admin/v1/iam/groups', method: 'GET' });
  });

  it('creates a group', async () => {
    const fetchMock = stubFetch(201, platform);
    await createGroup({ name: '平台部', parent_id: 'root', sort_order: 3 });
    expect(lastCall(fetchMock)).toEqual({
      url: '/api/admin/v1/iam/groups',
      method: 'POST',
      body: { name: '平台部', parent_id: 'root', sort_order: 3 },
    });
  });

  it('patches a group, keeping an explicit null parent', async () => {
    const fetchMock = stubFetch(200, platform);
    await updateGroup('g/1', { parent_id: null });
    expect(lastCall(fetchMock)).toEqual({
      url: '/api/admin/v1/iam/groups/g%2F1',
      method: 'PATCH',
      body: { parent_id: null },
    });
  });

  it('deletes a group', async () => {
    const fetchMock = stubFetch(204);
    await expect(deleteGroup('g1')).resolves.toBeUndefined();
    expect(lastCall(fetchMock)).toMatchObject({
      url: '/api/admin/v1/iam/groups/g1',
      method: 'DELETE',
    });
  });

  it('lists members with filters and cursor', async () => {
    const page = { items: [], next_cursor: null, has_more: false, total: 0, total_capped: false };
    const fetchMock = stubFetch(200, page);
    await listGroupMembers('g1', { q: '张', include_descendants: false, cursor: 'c2' });
    expect(lastCall(fetchMock)).toMatchObject({
      url: '/api/admin/v1/iam/groups/g1/members?q=%E5%BC%A0&include_descendants=false&cursor=c2',
      method: 'GET',
    });
  });

  it('adds members in one request', async () => {
    const fetchMock = stubFetch(204);
    await addGroupMembers('g1', ['u1', 'u2']);
    expect(lastCall(fetchMock)).toEqual({
      url: '/api/admin/v1/iam/groups/g1/members',
      method: 'POST',
      body: { user_ids: ['u1', 'u2'] },
    });
  });

  it('removes a member', async () => {
    const fetchMock = stubFetch(204);
    await removeGroupMember('g1', 'u1');
    expect(lastCall(fetchMock)).toMatchObject({
      url: '/api/admin/v1/iam/groups/g1/members/u1',
      method: 'DELETE',
    });
  });
});
