import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  deleteRole,
  listRoleBindings,
  type PermissionOut,
  type RoleOut,
  updateRole,
} from '@/api/roles';
import { setI18nLocale } from '@/plugins/i18n';
import { findByText, flush, mount, unmountAll } from '@/testing';
import RoleDetail from './RoleDetail.vue';

vi.mock('@/api/roles', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/roles')>()),
  deleteRole: vi.fn(),
  listRoleBindings: vi.fn(),
  updateRole: vi.fn(),
}));

function role(extra: Partial<RoleOut> = {}): RoleOut {
  return {
    id: 'builder',
    name: '搭建者',
    description: '新建智能体和工具',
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

const superAdmin = role({
  id: 'role_super_admin',
  name: '超级管理员',
  description: '',
  is_system: true,
  permissions: [],
  group_bindable: false,
});
const catalog: PermissionOut[] = [
  { code: 'agent.create', label: '新建智能体', group: '智能体', group_bindable: true },
  { code: 'audit.log.read', label: '查看审计日志', group: '审计', group_bindable: false },
];
const MANAGER = { permissions: ['iam.role.read', 'iam.role.manage', 'agent.create'] };

describe('RoleDetail', () => {
  beforeEach(() => {
    vi.mocked(deleteRole).mockReset();
    vi.mocked(listRoleBindings).mockReset();
    vi.mocked(listRoleBindings).mockResolvedValue([]);
  });

  afterEach(() => {
    unmountAll();
    setI18nLocale('zh-CN');
  });

  it('shows the name, description and the permissions tab', async () => {
    const { root } = mount(RoleDetail, { role: role(), catalog }, MANAGER);
    await flush();

    expect(root.querySelector('h2')?.textContent).toBe('搭建者');
    expect(root.querySelector('.role-detail__description')?.textContent).toBe('新建智能体和工具');
    expect([...root.querySelectorAll('.el-tabs__item')].map((tab) => tab.textContent)).toEqual([
      '权限',
      '成员',
    ]);
    expect(root.querySelector('[data-code="agent.create"]')).not.toBeNull();
    // 成员页签打开时才加载
    expect(listRoleBindings).not.toHaveBeenCalled();
  });

  it('offers edit and delete only for roles you can manage', async () => {
    const onEdit = vi.fn();
    mount(RoleDetail, { role: role(), catalog, onEdit }, MANAGER);
    await flush();
    findByText('编辑')?.click();
    expect(onEdit).toHaveBeenCalled();
    expect(findByText('删除')).toBeDefined();
    unmountAll();

    // 系统角色
    mount(RoleDetail, { role: superAdmin, catalog }, { superAdmin: true });
    await flush();
    expect(findByText('编辑')).toBeUndefined();
    unmountAll();

    // 超出自己权限的角色
    mount(RoleDetail, { role: role({ permissions: ['audit.log.read'] }), catalog }, MANAGER);
    await flush();
    expect(findByText('编辑')).toBeUndefined();
    expect(findByText('删除')).toBeUndefined();
    unmountAll();

    // 没有 iam.role.manage
    mount(
      RoleDetail,
      { role: role(), catalog },
      { permissions: ['iam.role.read', 'agent.create'] },
    );
    await flush();
    expect(findByText('编辑')).toBeUndefined();
  });

  it('deletes after stating who loses the permissions', async () => {
    vi.mocked(deleteRole).mockResolvedValue();
    const onDeleted = vi.fn();
    mount(
      RoleDetail,
      { role: role({ user_count: 3, group_count: 1 }), catalog, onDeleted },
      MANAGER,
    );
    await flush();
    findByText('删除')?.click();
    await flush();

    const box = document.querySelector('.el-message-box') as HTMLElement;
    expect(box.querySelector('.el-message-box__title')?.textContent).toBe('删除角色');
    expect(box.textContent).toContain(
      '「搭建者」已分配给 3 人、1 个部门，删除后他们将失去这些权限。',
    );
    findByText('删除', 'button', box)?.click();
    await flush();

    expect(deleteRole).toHaveBeenCalledWith('builder');
    expect(onDeleted).toHaveBeenCalled();
  });

  it('states the impact in English too', async () => {
    setI18nLocale('en');
    mount(RoleDetail, { role: role({ user_count: 1, group_count: 2 }), catalog }, MANAGER);
    await flush();
    findByText('Delete')?.click();
    await flush();
    expect(document.querySelector('.el-message-box')?.textContent).toContain(
      '1 user, 2 departments',
    );
  });

  it('keeps it short for a role nobody has', async () => {
    mount(RoleDetail, { role: role(), catalog }, MANAGER);
    await flush();
    findByText('删除')?.click();
    await flush();
    expect(document.querySelector('.el-message-box')?.textContent).toContain(
      '删除「搭建者」后无法恢复。',
    );
  });

  it('stays on the members tab when another role is selected', async () => {
    const { root, props } = mount(RoleDetail, { role: role(), catalog }, MANAGER);
    await flush();
    root.querySelector<HTMLElement>('#tab-members')?.click();
    await flush();
    expect(listRoleBindings).toHaveBeenCalledWith('builder', expect.any(AbortSignal));

    props.role = superAdmin;
    await flush();
    expect(root.querySelector('.el-tabs__item.is-active')?.textContent).toBe('成员');
    expect(vi.mocked(listRoleBindings).mock.calls.at(-1)?.[0]).toBe('role_super_admin');
  });

  it('passes the saved role up', async () => {
    const saved = role({ permissions: [] });
    vi.mocked(updateRole).mockResolvedValue(saved);
    const onChanged = vi.fn();
    const { root } = mount(RoleDetail, { role: role(), catalog, onChanged }, MANAGER);
    await flush();
    root.querySelector<HTMLInputElement>('[data-code="agent.create"] input')?.click();
    await flush();
    findByText('保存')?.click();
    await flush();

    expect(updateRole).toHaveBeenCalledWith('builder', { permissions: [] });
    expect(onChanged).toHaveBeenCalledWith(saved);
  });

  it('shows permissions read-only to those who cannot manage the role', async () => {
    const { root } = mount(
      RoleDetail,
      { role: role(), catalog },
      { permissions: ['iam.role.read'] },
    );
    await flush();
    expect(root.querySelectorAll('.el-checkbox.is-disabled')).toHaveLength(catalog.length);
    expect(findByText('保存')).toBeUndefined();
  });
});
