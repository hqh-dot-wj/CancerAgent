import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createUser, updateUser, type UserOut } from '@/api/users';
import { findByText, flush, mount, typeInto, unmountAll } from '@/testing';
import UserCreateDialog from './UserCreateDialog.vue';
import UserProfileDialog from './UserProfileDialog.vue';

vi.mock('@/api/users', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/users')>()),
  createUser: vi.fn(),
  updateUser: vi.fn(),
}));

const MANAGER = { permissions: ['iam.user.read', 'iam.user.manage'] };
const INVISIBLE = '不能包含不可见字符或控制字符';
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

function field(name: string): HTMLInputElement {
  return document.querySelector<HTMLInputElement>(`[name="${name}"]`) as HTMLInputElement;
}

/** 挂在该字段下面的错误文字 */
function errorUnder(name: string): string {
  const item = field(name).closest('.el-form-item');
  return item?.querySelector('.el-form-item__error')?.textContent?.trim() ?? '';
}

function hiddenSubmit(): HTMLButtonElement | null {
  return document.querySelector<HTMLButtonElement>('form button[type="submit"]');
}

function openCreate() {
  const onCreated = vi.fn();
  const mounted = mount(
    UserCreateDialog,
    {
      modelValue: true,
      groups: [],
      onCreated,
      'onUpdate:modelValue': (value: boolean) => {
        mounted.props.modelValue = value;
      },
    },
    MANAGER,
  );
  return { ...mounted, onCreated };
}

function openProfile() {
  const onSaved = vi.fn();
  const mounted = mount(
    UserProfileDialog,
    {
      modelValue: true,
      user: alice,
      onSaved,
      'onUpdate:modelValue': (value: boolean) => {
        mounted.props.modelValue = value;
      },
    },
    MANAGER,
  );
  return { ...mounted, onSaved };
}

describe('UserCreateDialog', () => {
  beforeEach(() => {
    vi.mocked(createUser).mockReset();
  });

  afterEach(unmountAll);

  it('checks the display name before creating', async () => {
    openCreate();
    await flush();
    typeInto(field('username'), 'bob');
    typeInto(field('display_name'), '鲍勃\u200b');
    await flush();
    findByText('新建用户')?.click();

    await vi.waitFor(() => expect(errorUnder('display_name')).toBe(INVISIBLE));
    expect(createUser).not.toHaveBeenCalled();

    typeInto(field('display_name'), '鲍勃');
    await vi.waitFor(() => expect(errorUnder('display_name')).toBe(''));
  });

  it('submits through the hidden button that Enter uses', async () => {
    vi.mocked(createUser).mockResolvedValue({ user: alice, initial_password: 'secret' });
    const { onCreated } = openCreate();
    await flush();
    typeInto(field('username'), 'alice');
    typeInto(field('display_name'), '爱丽丝');
    await flush();

    expect(hiddenSubmit()?.tabIndex).toBe(-1);
    hiddenSubmit()?.click();
    await flush();
    expect(createUser).toHaveBeenCalledTimes(1);
    expect(onCreated).toHaveBeenCalledWith(alice);
  });
});

describe('UserProfileDialog', () => {
  beforeEach(() => {
    vi.mocked(updateUser).mockReset();
  });

  afterEach(unmountAll);

  it('checks the display name before saving', async () => {
    openProfile();
    await flush();
    typeInto(field('display_name'), '爱丽\u2028丝');
    await flush();
    findByText('保存')?.click();

    await vi.waitFor(() => expect(errorUnder('display_name')).toBe(INVISIBLE));
    expect(updateUser).not.toHaveBeenCalled();
  });

  it('submits through the hidden button that Enter uses', async () => {
    const renamed = { ...alice, display_name: '爱丽丝二号' };
    vi.mocked(updateUser).mockResolvedValue(renamed);
    const { onSaved } = openProfile();
    await flush();
    typeInto(field('display_name'), '爱丽丝二号');
    await flush();

    expect(hiddenSubmit()?.tabIndex).toBe(-1);
    hiddenSubmit()?.click();
    await flush();
    expect(updateUser).toHaveBeenCalledWith('u-alice', { display_name: '爱丽丝二号' });
    expect(onSaved).toHaveBeenCalledWith(renamed);
  });
});
