import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  createRole,
  deleteRole,
  listPermissions,
  listRoleBindings,
  listRoles,
  type PermissionOut,
  type RoleOut,
  updateRole,
} from '@/api/roles';
import { findByText, flush, mount, typeInto, unmountAll } from '@/testing';
import RolesView from '../RolesView.vue';

vi.mock('@/api/roles', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/roles')>()),
  listRoles: vi.fn(),
  listPermissions: vi.fn(),
  createRole: vi.fn(),
  updateRole: vi.fn(),
  deleteRole: vi.fn(),
  listRoleBindings: vi.fn(),
}));

function role(id: string, name: string, extra: Partial<RoleOut> = {}): RoleOut {
  return {
    id,
    name,
    description: '',
    is_system: false,
    permissions: ['agent.create'],
    group_bindable: true,
    user_count: 0,
    group_count: 0,
    created_at: '2026-12-20T00:00:00Z',
    updated_at: '2026-12-20T00:00:00Z',
    ...extra,
  };
}

const superAdmin = role('role_super_admin', '超级管理员', {
  is_system: true,
  permissions: [],
  group_bindable: false,
  user_count: 1,
});
const builder = role('builder', '搭建者', { user_count: 3 });
const catalog: PermissionOut[] = [
  { code: 'agent.create', label: '新建智能体', group: '智能体', group_bindable: true },
];

const READER = { permissions: ['iam.role.read'] };
const MANAGER = { permissions: ['iam.role.read', 'iam.role.manage', 'agent.create'] };

function listItems(root: HTMLElement): string[] {
  return [...root.querySelectorAll('.role-list__name')].map((item) => item.textContent ?? '');
}

function selectRole(root: HTMLElement, name: string): void {
  const label = [...root.querySelectorAll('.role-list__name')].find(
    (item) => item.textContent === name,
  );
  label?.closest('button')?.click();
}

function detailName(root: HTMLElement): string | null | undefined {
  return root.querySelector('.role-detail__name')?.textContent;
}

describe('RolesView', () => {
  beforeEach(() => {
    vi.mocked(listRoles).mockReset();
    vi.mocked(listRoles).mockResolvedValue([superAdmin, builder]);
    vi.mocked(listPermissions).mockReset();
    vi.mocked(listPermissions).mockResolvedValue(catalog);
    vi.mocked(createRole).mockReset();
    vi.mocked(updateRole).mockReset();
    vi.mocked(deleteRole).mockReset();
    vi.mocked(listRoleBindings).mockReset();
    vi.mocked(listRoleBindings).mockResolvedValue([]);
  });

  afterEach(unmountAll);

  it('selects the first role and shows "all permissions" for the super admin', async () => {
    const { root } = mount(RolesView, {}, READER);
    await flush();

    expect(root.querySelector('h1')?.textContent).toBe('角色');
    expect(listItems(root)).toEqual(['超级管理员', '搭建者']);
    expect(detailName(root)).toBe('超级管理员');
    expect(root.querySelector('.role-permissions__all')?.textContent).toBe('全部权限');
    expect(findByText('新建角色')).toBeUndefined();

    selectRole(root, '搭建者');
    await flush();
    expect(detailName(root)).toBe('搭建者');
    expect(root.querySelector('[data-code="agent.create"]')?.classList.contains('is-checked')).toBe(
      true,
    );
  });

  it('creates a role and selects it so its permissions can be ticked', async () => {
    const ops = role('ops', '运维', { permissions: [] });
    vi.mocked(createRole).mockResolvedValue(ops);
    const { root } = mount(RolesView, {}, MANAGER);
    await flush();

    findByText('新建角色')?.click();
    await flush();
    typeInto(document.querySelector('input[name="name"]') as HTMLInputElement, '运维');
    await flush();
    vi.mocked(listRoles).mockResolvedValue([superAdmin, builder, ops]);
    findByText('保存', 'button', document.querySelector('.el-dialog') as HTMLElement)?.click();
    await flush();
    await flush();

    expect(createRole).toHaveBeenCalledWith({ name: '运维', description: '', permissions: [] });
    expect(listPermissions).toHaveBeenCalledTimes(1);
    expect(detailName(root)).toBe('运维');
    expect(
      root.querySelector('[data-code="agent.create"]')?.classList.contains('is-disabled'),
    ).toBe(false);
  });

  it('updates the list in place after saving permissions', async () => {
    vi.mocked(listRoles).mockResolvedValue([builder, superAdmin]);
    vi.mocked(updateRole).mockResolvedValue({ ...builder, permissions: [] });
    const { root } = mount(RolesView, {}, MANAGER);
    await flush();

    root.querySelector<HTMLInputElement>('[data-code="agent.create"] input')?.click();
    await flush();
    findByText('保存')?.click();
    await flush();

    expect(listRoles).toHaveBeenCalledTimes(1);
    expect(root.querySelector('[data-code="agent.create"]')?.classList.contains('is-checked')).toBe(
      false,
    );
    expect(findByText('保存')?.hasAttribute('disabled')).toBe(true);
  });

  it('selects the first remaining role after deleting', async () => {
    vi.mocked(listRoles).mockResolvedValue([builder, superAdmin]);
    vi.mocked(deleteRole).mockResolvedValue();
    const { root } = mount(RolesView, {}, MANAGER);
    await flush();
    expect(detailName(root)).toBe('搭建者');

    findByText('删除')?.click();
    await flush();
    vi.mocked(listRoles).mockResolvedValue([superAdmin]);
    findByText('删除', 'button', document.querySelector('.el-message-box') as HTMLElement)?.click();
    await flush();
    await flush();

    expect(deleteRole).toHaveBeenCalledWith('builder');
    expect(detailName(root)).toBe('超级管理员');
  });

  it('opens the form with the selected role to edit it', async () => {
    vi.mocked(listRoles).mockResolvedValue([builder, superAdmin]);
    mount(RolesView, {}, MANAGER);
    await flush();
    findByText('编辑')?.click();
    await flush();
    expect(document.querySelector('.el-dialog__title')?.textContent).toBe('编辑角色');
    expect(document.querySelector<HTMLInputElement>('input[name="name"]')?.value).toBe('搭建者');
  });

  it('shows a retry when loading fails', async () => {
    vi.mocked(listPermissions).mockRejectedValueOnce(new TypeError('Failed to fetch'));
    const { root } = mount(RolesView, {}, READER);
    await flush();
    expect(root.textContent).toContain('加载失败');

    findByText('重试')?.click();
    await flush();
    expect(listItems(root)).toEqual(['超级管理员', '搭建者']);
  });
});
