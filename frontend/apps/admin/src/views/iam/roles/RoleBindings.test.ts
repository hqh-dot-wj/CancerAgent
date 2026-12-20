import { ProblemDetailError } from '@agent-platform/api-client';
import { formatDateTime } from '@agent-platform/shared';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { type BindingOut, listRoleBindings, removeRoleBinding, type RoleOut } from '@/api/roles';
import { findByText, flush, ME_ID, mount, probeTableColumns, unmountAll } from '@/testing';
import RoleBindings from './RoleBindings.vue';

vi.mock('@/api/roles', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/roles')>()),
  listRoleBindings: vi.fn(),
  removeRoleBinding: vi.fn(),
}));

function role(extra: Partial<RoleOut> = {}): RoleOut {
  return {
    id: 'builder',
    name: '搭建者',
    description: '',
    is_system: false,
    permissions: ['agent.create'],
    group_bindable: true,
    user_count: 2,
    group_count: 1,
    created_at: '2026-12-20T00:00:00Z',
    updated_at: '2026-12-20T00:00:00Z',
    ...extra,
  };
}

const superAdmin = role({
  id: 'role_super_admin',
  name: '超级管理员',
  is_system: true,
  permissions: [],
  group_bindable: false,
});

const GRANTED_AT = '2026-12-01T08:00:00Z';
const bindings: BindingOut[] = [
  {
    subject: { subject_type: 'user', subject_id: 'u1', name: '爱丽丝', detail: 'alice' },
    granted_by: { id: 'u9', username: 'root', display_name: '管理员' },
    granted_at: GRANTED_AT,
  },
  {
    subject: {
      subject_type: 'group',
      subject_id: 'g1',
      name: '平台部',
      detail: '研发中心 / 平台部',
    },
    granted_by: null,
    granted_at: GRANTED_AT,
  },
  {
    subject: { subject_type: 'user', subject_id: ME_ID, name: '我', detail: 'me' },
    granted_by: null,
    granted_at: GRANTED_AT,
  },
];

const READER = { permissions: ['iam.role.read'] };
const ASSIGNER = { permissions: ['iam.role.read', 'iam.role.assign', 'agent.create'] };

function rows(): string[][] {
  return [...document.querySelectorAll('.el-table__body tr')].map((row) =>
    [...row.querySelectorAll('td')].map((cell) => cell.textContent?.trim() ?? ''),
  );
}

function removeButtons(): HTMLButtonElement[] {
  return [...document.querySelectorAll<HTMLButtonElement>('.el-table__body button')];
}

describe('RoleBindings', () => {
  beforeEach(() => {
    vi.mocked(listRoleBindings).mockReset();
    vi.mocked(listRoleBindings).mockResolvedValue(bindings);
    vi.mocked(removeRoleBinding).mockReset();
  });

  afterEach(unmountAll);

  it('lists who has the role, who granted it and when', async () => {
    mount(RoleBindings, { role: role() }, READER);
    await flush();

    expect(listRoleBindings).toHaveBeenCalledWith('builder', expect.any(AbortSignal));
    const time = formatDateTime(GRANTED_AT);
    expect(rows()).toEqual([
      ['爱丽丝alice', '管理员', time],
      ['平台部研发中心 / 平台部', '—', time],
      ['我me', '—', time],
    ]);
    // 只读：没有添加和移除
    expect(findByText('添加成员')).toBeUndefined();
    expect(removeButtons()).toHaveLength(0);
  });

  it('removes a department after explaining who loses the role, never your own row', async () => {
    vi.mocked(removeRoleBinding).mockResolvedValue();
    const onChanged = vi.fn();
    mount(RoleBindings, { role: role(), onChanged }, ASSIGNER);
    await flush();

    expect(removeButtons()).toHaveLength(2);
    // 没有 iam.directory.read：不能添加
    expect(findByText('添加成员')).toBeUndefined();
    removeButtons()[1]?.click();
    await flush();

    const box = document.querySelector('.el-message-box') as HTMLElement;
    expect(box.textContent).toContain(
      '移除后，「平台部」及其下级部门的成员将失去「搭建者」的权限。',
    );
    findByText('移除', 'button', box)?.click();
    await flush();

    expect(removeRoleBinding).toHaveBeenCalledWith('builder', {
      subject_type: 'group',
      subject_id: 'g1',
    });
    expect(onChanged).toHaveBeenCalled();
    expect(listRoleBindings).toHaveBeenCalledTimes(2);
  });

  it('explains what removing a user means', async () => {
    mount(RoleBindings, { role: role() }, ASSIGNER);
    await flush();
    removeButtons()[0]?.click();
    await flush();
    expect(document.querySelector('.el-message-box')?.textContent).toContain(
      '移除后，爱丽丝 将失去「搭建者」的权限。',
    );
  });

  it('shows the error when the last super admin would be revoked', async () => {
    vi.mocked(removeRoleBinding).mockRejectedValue(
      new ProblemDetailError({
        type: 'about:blank',
        title: 'last',
        status: 409,
        code: 'LAST_SUPER_ADMIN',
      }),
    );
    mount(RoleBindings, { role: superAdmin }, { superAdmin: true });
    await flush();
    removeButtons()[0]?.click();
    await flush();

    const box = document.querySelector('.el-message-box') as HTMLElement;
    expect(box.textContent).toContain('移除后，爱丽丝 将不再是超级管理员。');
    findByText('移除', 'button', box)?.click();
    await flush();
    expect(document.querySelector('.el-message--error')?.textContent).toContain(
      '至少要保留一个启用中的超级管理员',
    );
  });

  it('leaves the super admin role to super admins', async () => {
    mount(
      RoleBindings,
      { role: superAdmin },
      { permissions: ['iam.role.read', 'iam.role.assign', 'iam.directory.read'] },
    );
    await flush();
    expect(removeButtons()).toHaveLength(0);
    expect(findByText('添加成员')).toBeUndefined();
  });

  it('opens the add dialog with the directory permission', async () => {
    mount(
      RoleBindings,
      { role: role() },
      { permissions: [...ASSIGNER.permissions, 'iam.directory.read'] },
    );
    await flush();
    findByText('添加成员')?.click();
    await flush();
    expect(document.querySelector('.el-dialog__title')?.textContent).toBe('添加成员');
  });

  it('reloads when another role is shown', async () => {
    const { props } = mount(RoleBindings, { role: role() }, READER);
    await flush();
    props.role = superAdmin;
    await flush();
    expect(vi.mocked(listRoleBindings).mock.calls.at(-1)?.[0]).toBe('role_super_admin');
  });

  it('shows the empty state and a retry when loading fails', async () => {
    vi.mocked(listRoleBindings).mockResolvedValueOnce([]);
    const { root, props } = mount(RoleBindings, { role: role() }, READER);
    await flush();
    expect(root.textContent).toContain('暂无成员');

    vi.mocked(listRoleBindings).mockRejectedValueOnce(new TypeError('Failed to fetch'));
    props.role = superAdmin;
    await flush();
    expect(root.textContent).toContain('加载失败');
    findByText('重试')?.click();
    await flush();
    expect(rows()).toHaveLength(bindings.length);
  });

  it('renders every column for a row without fields', async () => {
    mount(RoleBindings, { role: role() }, ASSIGNER);
    await flush();

    const probe = probeTableColumns();
    expect(probe.failures).toEqual([]);
    expect(probe.probed).toBeGreaterThan(0);
  });
});
