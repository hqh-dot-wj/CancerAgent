import { afterEach, describe, expect, it } from 'vitest';
import type { UserOut } from '@/api/users';
import { flush, mount, unmountAll } from '@/testing';
import UserDrawer from './UserDrawer.vue';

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
  groups: [],
  roles: [],
};

describe('UserDrawer', () => {
  afterEach(unmountAll);

  it('is named after the user', async () => {
    mount(
      UserDrawer,
      { user: alice, groups: [], roles: [], modelValue: true },
      { permissions: ['iam.user.read'] },
    );
    await flush();

    const drawer = document.querySelector('.el-drawer');
    const titleId = drawer?.getAttribute('aria-labelledby') ?? '';
    expect(titleId).not.toBe('');
    expect(document.getElementById(titleId)?.textContent).toBe('爱丽丝');
  });
});
