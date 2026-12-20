import { afterEach, describe, expect, it, vi } from 'vitest';
import { searchTransferTargets, TRANSFER_TARGET_LIMIT } from './transferTargets';

const page = {
  items: [
    {
      id: 'u1',
      username: 'alice',
      display_name: '爱丽丝',
      email: null,
      status: 'active',
      locked: false,
      must_change_password: false,
      is_super_admin: false,
      last_login_at: null,
      created_at: '2026-12-20T08:00:00Z',
      groups: [],
      roles: [],
    },
  ],
  next_cursor: null,
  has_more: false,
  total: 1,
  total_capped: false,
};

describe('searchTransferTargets', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('searches active users and maps them to user subjects', async () => {
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValue(
        new Response(JSON.stringify(page), { headers: { 'content-type': 'application/json' } }),
      );
    vi.stubGlobal('fetch', fetchMock);

    const found = await searchTransferTargets({ q: '爱丽' }, new AbortController().signal);

    expect(found).toEqual([
      { subject_type: 'user', subject_id: 'u1', name: '爱丽丝', detail: 'alice' },
    ]);
    const url = new URL(String(fetchMock.mock.calls[0]?.[0]), 'http://localhost');
    expect(url.pathname).toBe('/api/admin/v1/iam/users');
    expect(url.searchParams.get('q')).toBe('爱丽');
    expect(url.searchParams.get('status')).toBe('active');
    expect(url.searchParams.get('limit')).toBe(String(TRANSFER_TARGET_LIMIT));
  });
});
