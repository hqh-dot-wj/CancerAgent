import { afterEach, describe, expect, it } from 'vitest';
import type { UserOut } from '@/api/users';
import { useCursorList } from '@/composables/useCursorList';
import { flush, mount, probeTableColumns, unmountAll } from '@/testing';
import UserTable from './UserTable.vue';

const alice: UserOut = {
  id: 'u-alice',
  username: 'alice',
  display_name: '爱丽丝',
  email: null,
  status: 'active',
  locked: false,
  must_change_password: false,
  is_super_admin: false,
  last_login_at: null,
  created_at: '2026-12-01T00:00:00Z',
  groups: [{ id: 'rd', name: '研发中心' }],
  roles: [{ id: 'builder', name: '搭建者', is_system: false }],
};

describe('UserTable', () => {
  afterEach(unmountAll);

  it('renders every column for a row without fields', async () => {
    const list = useCursorList<UserOut>(async () => ({
      items: [alice],
      next_cursor: null,
      has_more: false,
      total: 1,
      total_capped: false,
    }));
    const { root } = mount(UserTable, { list }, { permissions: ['iam.user.read'] });
    await flush();

    expect(root.textContent).toContain('研发中心');
    expect(root.textContent).toContain('搭建者');
    const probe = probeTableColumns();
    expect(probe.failures).toEqual([]);
    expect(probe.probed).toBeGreaterThan(0);
  });
});
