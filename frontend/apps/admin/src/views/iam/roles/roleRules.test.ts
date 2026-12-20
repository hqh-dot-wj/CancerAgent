import { describe, expect, it } from 'vitest';
import type { PermissionOut, RoleOut } from '@/api/roles';
import {
  type Actor,
  actorOf,
  bindableSubjectTypes,
  bindingExclusions,
  bindingInput,
  canAddRoleMembers,
  canAssignRole,
  canManageRole,
  groupPermissions,
  isSelfSubject,
  orderedPermissions,
  permissionBlock,
  pickSelectedRole,
  removalMessageKey,
  roleCreateInput,
  roleFormOf,
  roleUpdatePatch,
  roleUsage,
  samePermissions,
} from './roleRules';

function role(id: string, permissions: string[], extra: Partial<RoleOut> = {}): RoleOut {
  return {
    id,
    name: id,
    description: '',
    is_system: false,
    permissions,
    group_bindable: true,
    user_count: 0,
    group_count: 0,
    created_at: '2026-12-20T00:00:00Z',
    updated_at: '2026-12-20T00:00:00Z',
    ...extra,
  };
}

function actor(permissions: string[], isSuperAdmin = false): Actor {
  return { userId: 'me', isSuperAdmin, permissions: new Set(permissions) };
}

function permission(code: string, group: string, groupBindable = true): PermissionOut {
  return { code, label: code, group, group_bindable: groupBindable };
}

const superAdminRole = role('role_super_admin', [], { is_system: true, group_bindable: false });
const builder = role('builder', ['agent.create', 'tool.read']);
const auditor = role('auditor', ['audit.log.read'], { group_bindable: false });
const root = actor([], true);
const manager = actor(['iam.role.manage', 'iam.role.assign', 'agent.create', 'tool.read']);

describe('actorOf', () => {
  it('reads the user id, super admin flag and permissions from the session', () => {
    const permissions = new Set(['iam.role.read']);
    const me = {
      user: { id: 'u1', username: 'a', display_name: 'A', email: null },
      permissions: [...permissions],
      is_super_admin: false,
      must_change_password: false,
      password_policy: { min_length: 15, max_length: 128 },
    };
    expect(actorOf({ me, isSuperAdmin: false, permissions })).toEqual({
      userId: 'u1',
      isSuperAdmin: false,
      permissions,
    });
    expect(actorOf({ me: null, isSuperAdmin: false, permissions }).userId).toBe('');
  });
});

describe('canManageRole', () => {
  it('needs iam.role.manage', () => {
    expect(canManageRole(builder, actor(['agent.create', 'tool.read']))).toBe(false);
    expect(canManageRole(builder, manager)).toBe(true);
  });

  it('never allows changing the system role', () => {
    expect(canManageRole(superAdminRole, root)).toBe(false);
  });

  it('only allows roles within your own permissions unless you are a super admin', () => {
    expect(canManageRole(auditor, manager)).toBe(false);
    expect(canManageRole(auditor, root)).toBe(true);
  });
});

describe('canAssignRole', () => {
  it('needs iam.role.assign and applies the same subset rule', () => {
    expect(canAssignRole(builder, actor(['iam.role.manage', 'agent.create', 'tool.read']))).toBe(
      false,
    );
    expect(canAssignRole(builder, manager)).toBe(true);
    expect(canAssignRole(auditor, manager)).toBe(false);
  });

  it('leaves the super admin role to super admins', () => {
    // 超级管理员角色的 permissions 是空数组，子集判断会误放行
    expect(canAssignRole(superAdminRole, manager)).toBe(false);
    expect(canAssignRole(superAdminRole, root)).toBe(true);
  });

  it('needs the directory to add members', () => {
    expect(canAddRoleMembers(builder, manager)).toBe(false);
    expect(canAddRoleMembers(builder, actor([...manager.permissions, 'iam.directory.read']))).toBe(
      true,
    );
    expect(canAddRoleMembers(superAdminRole, root)).toBe(true);
  });
});

describe('permissionBlock', () => {
  const agentCreate = permission('agent.create', '智能体');
  const auditRead = permission('audit.log.read', '审计', false);
  const toolManage = permission('tool.manage', '工具', false);

  it('blocks codes you do not have, unless you are a super admin', () => {
    expect(permissionBlock(toolManage, builder, manager)).toBe('notOwned');
    expect(permissionBlock(toolManage, builder, root)).toBeUndefined();
    expect(permissionBlock(agentCreate, role('empty', []), manager)).toBeUndefined();
  });

  it('blocks personal-only codes once the role is assigned to a department', () => {
    const bound = role('bound', ['agent.create'], { group_count: 1 });
    expect(permissionBlock(auditRead, bound, root)).toBe('personalOnly');
    expect(permissionBlock(auditRead, { ...bound, group_count: 0 }, root)).toBeUndefined();
  });

  it('always lets you untick a code the role already has', () => {
    const legacy = role('legacy', ['audit.log.read'], { group_count: 2 });
    expect(permissionBlock(auditRead, legacy, manager)).toBeUndefined();
  });
});

describe('groupPermissions', () => {
  it('keeps the catalog order inside and across groups', () => {
    const catalog = [
      permission('iam.user.read', '用户与权限'),
      permission('audit.log.read', '审计'),
      permission('iam.role.read', '用户与权限'),
    ];
    expect(groupPermissions(catalog)).toEqual([
      { group: '用户与权限', items: [catalog[0], catalog[2]] },
      { group: '审计', items: [catalog[1]] },
    ]);
  });
});

describe('permission drafts', () => {
  const catalog = [permission('a.x', 'g'), permission('b.y', 'g'), permission('c.z', 'g')];

  it('compares drafts regardless of order', () => {
    expect(samePermissions(new Set(['b.y', 'a.x']), ['a.x', 'b.y'])).toBe(true);
    expect(samePermissions(new Set(['a.x']), ['a.x', 'b.y'])).toBe(false);
    expect(samePermissions(new Set(['a.x', 'c.z']), ['a.x', 'b.y'])).toBe(false);
  });

  it('submits in catalog order and drops codes outside the catalog', () => {
    expect(orderedPermissions(new Set(['c.z', 'gone', 'a.x']), catalog)).toEqual(['a.x', 'c.z']);
  });
});

describe('bindings', () => {
  it('lets departments be picked only for group-bindable roles', () => {
    expect(bindableSubjectTypes(builder)).toEqual(['user', 'group']);
    expect(bindableSubjectTypes(auditor)).toEqual(['user']);
    expect(bindableSubjectTypes(superAdminRole)).toEqual(['user']);
  });

  it('excludes bound subjects and yourself from the picker', () => {
    const bound = [
      { subject_type: 'group' as const, subject_id: 'g1', name: '平台部', detail: null },
    ];
    expect(bindingExclusions(bound, manager)).toEqual([
      { subject_type: 'group', subject_id: 'g1' },
      { subject_type: 'user', subject_id: 'me' },
    ]);
  });

  it('recognises your own row', () => {
    expect(isSelfSubject({ subject_type: 'user', subject_id: 'me' }, manager)).toBe(true);
    expect(isSelfSubject({ subject_type: 'group', subject_id: 'me' }, manager)).toBe(false);
    expect(isSelfSubject({ subject_type: 'user', subject_id: 'u2' }, manager)).toBe(false);
  });

  it('turns a picked subject into a binding, but never everyone', () => {
    expect(bindingInput({ subject_type: 'group', subject_id: 'g1', name: '平台部' })).toEqual({
      subject_type: 'group',
      subject_id: 'g1',
    });
    expect(
      bindingInput({ subject_type: 'everyone', subject_id: '*', name: '全员' }),
    ).toBeUndefined();
    expect(bindingInput(undefined)).toBeUndefined();
  });

  it('explains what removing means for each kind of member', () => {
    const user = { subject_type: 'user' as const, subject_id: 'u1' };
    const group = { subject_type: 'group' as const, subject_id: 'g1' };
    expect(removalMessageKey(superAdminRole, user)).toBe('roles.members.revokeSuperAdmin');
    expect(removalMessageKey(builder, user)).toBe('roles.members.removeUser');
    expect(removalMessageKey(builder, group)).toBe('roles.members.removeGroup');
  });
});

describe('roleUsage', () => {
  it('lists only non-zero counts', () => {
    expect(roleUsage({ user_count: 3, group_count: 1 })).toEqual([
      { key: 'roles.usage.users', count: 3 },
      { key: 'roles.usage.groups', count: 1 },
    ]);
    expect(roleUsage({ user_count: 0, group_count: 2 })).toEqual([
      { key: 'roles.usage.groups', count: 2 },
    ]);
    expect(roleUsage({ user_count: 0, group_count: 0 })).toEqual([]);
  });
});

describe('pickSelectedRole', () => {
  it('keeps the selection or falls back to the first role', () => {
    expect(pickSelectedRole([superAdminRole, builder], 'builder')).toBe('builder');
    expect(pickSelectedRole([superAdminRole, builder], 'deleted')).toBe('role_super_admin');
    expect(pickSelectedRole([], 'builder')).toBe('');
  });
});

describe('role form', () => {
  it('starts empty or from the role', () => {
    expect(roleFormOf()).toEqual({ name: '', description: '' });
    expect(roleFormOf({ ...builder, description: '新建智能体' })).toEqual({
      name: 'builder',
      description: '新建智能体',
    });
  });

  it('creates a role without permissions; they are ticked on the permissions tab', () => {
    expect(roleCreateInput({ name: ' 运维 ', description: ' 日常运维 ' })).toEqual({
      name: '运维',
      description: '日常运维',
      permissions: [],
    });
  });

  it('patches only changed, trimmed fields', () => {
    expect(roleUpdatePatch(builder, { name: ' builder ', description: '' })).toEqual({});
    expect(roleUpdatePatch(builder, { name: '搭建者', description: ' 新建 ' })).toEqual({
      name: '搭建者',
      description: '新建',
    });
  });
});
