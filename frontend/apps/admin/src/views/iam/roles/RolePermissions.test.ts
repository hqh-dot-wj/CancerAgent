import { ProblemDetailError } from '@agent-platform/api-client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { type PermissionOut, type RoleOut, updateRole } from '@/api/roles';
import { findByText, flush, mount, unmountAll } from '@/testing';
import RolePermissions from './RolePermissions.vue';

vi.mock('@/api/roles', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/roles')>()),
  updateRole: vi.fn(),
}));

const catalog: PermissionOut[] = [
  { code: 'iam.role.read', label: '查看角色', group: '用户与权限', group_bindable: false },
  {
    code: 'iam.directory.read',
    label: '查找用户和部门',
    group: '用户与权限',
    group_bindable: true,
  },
  { code: 'audit.log.read', label: '查看审计日志', group: '审计', group_bindable: false },
  { code: 'agent.create', label: '新建智能体', group: '智能体', group_bindable: true },
];

function role(extra: Partial<RoleOut> = {}): RoleOut {
  return {
    id: 'builder',
    name: '搭建者',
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

const MANAGER = {
  permissions: ['iam.role.read', 'iam.role.manage', 'iam.directory.read', 'agent.create'],
};

function box(code: string): HTMLElement {
  return document.querySelector<HTMLElement>(`[data-code="${code}"]`) as HTMLElement;
}

function tick(code: string): void {
  box(code).querySelector('input')?.click();
}

describe('RolePermissions', () => {
  beforeEach(() => {
    vi.mocked(updateRole).mockReset();
  });

  afterEach(unmountAll);

  it('shows "all permissions" for the super admin role', async () => {
    const superAdmin = role({ id: 'role_super_admin', is_system: true, permissions: [] });
    const { root } = mount(
      RolePermissions,
      { role: superAdmin, catalog, editable: false },
      MANAGER,
    );
    await flush();
    expect(root.textContent).toBe('全部权限');
    expect(root.querySelector('.el-checkbox')).toBeNull();
  });

  it('groups the catalog in order and shows what the role has, read-only', async () => {
    const { root } = mount(RolePermissions, { role: role(), catalog, editable: false }, MANAGER);
    await flush();

    expect([...root.querySelectorAll('h3')].map((heading) => heading.textContent)).toEqual([
      '用户与权限',
      '审计',
      '智能体',
    ]);
    expect(box('agent.create').classList.contains('is-checked')).toBe(true);
    expect(box('iam.role.read').classList.contains('is-checked')).toBe(false);
    expect(root.querySelectorAll('.el-checkbox.is-disabled')).toHaveLength(catalog.length);
    expect(box('audit.log.read').getAttribute('title')).toBeNull();
    expect(findByText('保存')).toBeUndefined();
  });

  it('greys out codes you do not have when editing', async () => {
    mount(RolePermissions, { role: role(), catalog, editable: true }, MANAGER);
    await flush();

    expect(box('audit.log.read').classList.contains('is-disabled')).toBe(true);
    expect(box('audit.log.read').getAttribute('title')).toBe('你没有这个权限');
    expect(box('iam.role.read').classList.contains('is-disabled')).toBe(false);
    expect(box('agent.create').classList.contains('is-disabled')).toBe(false);
  });

  it('greys out personal-only codes once the role is assigned to a department', async () => {
    mount(
      RolePermissions,
      { role: role({ group_count: 1 }), catalog, editable: true },
      {
        superAdmin: true,
      },
    );
    await flush();

    expect(box('iam.role.read').getAttribute('title')).toBe(
      '角色已分配给部门，不能加入只能授予个人的权限',
    );
    expect(box('audit.log.read').classList.contains('is-disabled')).toBe(true);
    expect(box('iam.directory.read').classList.contains('is-disabled')).toBe(false);
  });

  it('saves the whole list in catalog order', async () => {
    const saved = role({ permissions: ['agent.create', 'iam.directory.read'] });
    vi.mocked(updateRole).mockResolvedValue(saved);
    const onSaved = vi.fn();
    const { props } = mount(
      RolePermissions,
      { role: role(), catalog, editable: true, onSaved },
      MANAGER,
    );
    await flush();
    const save = findByText('保存');
    expect(save?.hasAttribute('disabled')).toBe(true);

    tick('iam.directory.read');
    await flush();
    expect(box('iam.directory.read').classList.contains('is-checked')).toBe(true);
    save?.click();
    await flush();

    expect(updateRole).toHaveBeenCalledWith('builder', {
      permissions: ['iam.directory.read', 'agent.create'],
    });
    expect(onSaved).toHaveBeenCalledWith(saved);

    // 父组件换上保存后的角色：草稿与之一致，按钮回到不可点
    props.role = saved;
    await flush();
    expect(findByText('保存')?.hasAttribute('disabled')).toBe(true);
  });

  it('reverts unsaved changes', async () => {
    mount(RolePermissions, { role: role(), catalog, editable: true }, MANAGER);
    await flush();
    tick('agent.create');
    await flush();
    expect(box('agent.create').classList.contains('is-checked')).toBe(false);

    findByText('还原')?.click();
    await flush();
    expect(box('agent.create').classList.contains('is-checked')).toBe(true);
    expect(findByText('保存')?.hasAttribute('disabled')).toBe(true);
  });

  it('keeps unsaved ticks when only the counts change', async () => {
    const { props } = mount(RolePermissions, { role: role(), catalog, editable: true }, MANAGER);
    await flush();
    tick('iam.directory.read');
    await flush();
    props.role = role({ user_count: 3 });
    await flush();
    expect(box('iam.directory.read').classList.contains('is-checked')).toBe(true);
  });

  it('shows the error when saving is refused', async () => {
    vi.mocked(updateRole).mockRejectedValue(
      new ProblemDetailError({
        type: 'about:blank',
        title: 'forbidden',
        status: 403,
        code: 'PRIVILEGE_ESCALATION',
      }),
    );
    const onSaved = vi.fn();
    mount(RolePermissions, { role: role(), catalog, editable: true, onSaved }, MANAGER);
    await flush();
    tick('iam.directory.read');
    await flush();
    findByText('保存')?.click();
    await flush();

    expect(onSaved).not.toHaveBeenCalled();
    expect(document.querySelector('.el-message--error')?.textContent).toContain(
      '不能操作超出自己权限的角色',
    );
    expect(box('iam.directory.read').classList.contains('is-checked')).toBe(true);
  });
});
