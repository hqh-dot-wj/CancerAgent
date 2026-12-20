import { ProblemDetailError } from '@agent-platform/api-client';
import { describe, expect, it } from 'vitest';
import type { RoleOut } from '@/api/roles';
import type { UserOut } from '@/api/users';
import {
  type Actor,
  afterDeleteFailure,
  afterPasswordReset,
  canAssignRole,
  canRevokeSession,
  canSubmitDelete,
  revocableCount,
  roleOptions,
  superAdminChange,
  userActionRules,
  userStatusTag,
  withRoles,
} from './userRules';

const SUPER = 'role_super_admin';

function user(patch: Partial<UserOut> = {}): UserOut {
  return {
    id: 'target',
    username: 'bob',
    display_name: '鲍勃',
    email: null,
    status: 'active',
    locked: false,
    must_change_password: false,
    is_super_admin: false,
    last_login_at: null,
    created_at: '2026-12-20T08:00:00Z',
    groups: [],
    roles: [],
    ...patch,
  };
}

function actor(patch: Partial<Actor> = {}): Actor {
  return { userId: 'me', isSuperAdmin: false, permissions: new Set(), ...patch };
}

function role(id: string, permissions: string[] = [], isSystem = false): RoleOut {
  return {
    id,
    name: id,
    description: '',
    is_system: isSystem,
    permissions,
    group_bindable: !isSystem,
    user_count: 0,
    group_count: 0,
    created_at: '2026-12-20T08:00:00Z',
    updated_at: '2026-12-20T08:00:00Z',
  };
}

function problem(code: string): ProblemDetailError {
  return new ProblemDetailError({ type: 'about:blank', title: code, status: 409, code });
}

describe('userStatusTag', () => {
  it('shows disabled first, then locked, otherwise active', () => {
    expect(userStatusTag({ status: 'disabled', locked: true })).toEqual({
      key: 'disabled',
      tone: 'info',
    });
    expect(userStatusTag({ status: 'active', locked: true })).toEqual({
      key: 'locked',
      tone: 'warning',
    });
    expect(userStatusTag({ status: 'active', locked: false })).toEqual({
      key: 'active',
      tone: 'success',
    });
  });
});

describe('userActionRules', () => {
  it('allows everything on another active user', () => {
    expect(userActionRules(user(), actor())).toEqual({
      editProfile: true,
      editGroups: true,
      editRoles: true,
      disable: true,
      enable: false,
      unlock: false,
      resetPassword: true,
      delete: true,
      sessions: true,
    });
  });

  it('on yourself only keeps the profile, unlock and sessions', () => {
    const self = user({ id: 'me', locked: true });
    expect(userActionRules(self, actor())).toEqual({
      editProfile: true,
      editGroups: false,
      editRoles: false,
      disable: false,
      enable: false,
      unlock: true,
      resetPassword: false,
      delete: false,
      sessions: true,
    });
  });

  it('hides every action on a super admin unless you are one', () => {
    const target = user({ is_super_admin: true, locked: true });
    expect(Object.values(userActionRules(target, actor())).some(Boolean)).toBe(false);
    expect(userActionRules(target, actor({ isSuperAdmin: true }))).toMatchObject({
      disable: true,
      unlock: true,
      delete: true,
      editRoles: true,
    });
  });

  it('swaps disable for enable and drops unlock on a disabled user', () => {
    const rules = userActionRules(user({ status: 'disabled', locked: true }), actor());
    expect(rules).toMatchObject({ disable: false, enable: true, unlock: false });
  });
});

describe('canAssignRole', () => {
  const builder = role('role_builder', ['agent.create', 'tool.read']);

  it('keeps the super admin role for super admins', () => {
    expect(canAssignRole(role(SUPER, [], true), actor())).toBe(false);
    expect(canAssignRole(role(SUPER, [], true), actor({ isSuperAdmin: true }))).toBe(true);
  });

  it('only allows roles within your own permissions', () => {
    expect(canAssignRole(builder, actor({ permissions: new Set(['agent.create']) }))).toBe(false);
    expect(
      canAssignRole(builder, actor({ permissions: new Set(['agent.create', 'tool.read', 'x']) })),
    ).toBe(true);
    expect(canAssignRole(builder, actor({ isSuperAdmin: true }))).toBe(true);
  });
});

describe('roleOptions', () => {
  it('disables what you cannot assign and keeps bound roles missing from the list', () => {
    const roles = [role(SUPER, [], true), role('role_viewer', ['model.read'])];
    const bound = [{ id: 'role_gone', name: '旧角色', is_system: false }];
    const me = actor({ permissions: new Set(['model.read']) });

    expect(roleOptions(roles, bound, me)).toEqual([
      { id: SUPER, name: SUPER, isSystem: true, disabled: true },
      { id: 'role_viewer', name: 'role_viewer', isSystem: false, disabled: false },
      { id: 'role_gone', name: '旧角色', isSystem: false, disabled: true },
    ]);
    expect(roleOptions(roles, bound, actor({ isSuperAdmin: true })).every((o) => !o.disabled)).toBe(
      true,
    );
  });
});

describe('superAdminChange', () => {
  it('tells granting and revoking the super admin role apart', () => {
    expect(superAdminChange(['a'], ['a', SUPER])).toBe('grant');
    expect(superAdminChange([SUPER, 'a'], ['a'])).toBe('revoke');
    expect(superAdminChange([SUPER], [SUPER, 'a'])).toBeUndefined();
    expect(superAdminChange(['a'], ['b'])).toBeUndefined();
  });
});

describe('user updates without a UserOut response', () => {
  it('derives is_super_admin from the new roles', () => {
    const admin = withRoles(user(), [{ id: SUPER, name: '超级管理员', is_system: true }]);
    expect(admin).toMatchObject({ is_super_admin: true, roles: [{ id: SUPER }] });
    expect(withRoles(admin, []).is_super_admin).toBe(false);
  });

  it('marks a reset user as unlocked and pending a password change', () => {
    expect(afterPasswordReset(user({ locked: true }))).toMatchObject({
      locked: false,
      must_change_password: true,
    });
  });
});

describe('sessions', () => {
  it('never offers to sign out the current session on its own', () => {
    expect(canRevokeSession({ current: true })).toBe(false);
    expect(canRevokeSession({ current: false })).toBe(true);
    expect(revocableCount([{ current: true }, { current: false }, { current: false }])).toBe(2);
    expect(revocableCount([{ current: true }])).toBe(0);
  });
});

describe('deleting a user', () => {
  const initial = { transferRequired: false, transferTo: undefined };

  it('lets you submit without a transfer target until the backend asks for one', () => {
    expect(canSubmitDelete(initial)).toBe(true);
    const required = afterDeleteFailure(initial, problem('TRANSFER_REQUIRED'));
    expect(required.transferRequired).toBe(true);
    expect(canSubmitDelete(required)).toBe(false);
    expect(canSubmitDelete({ ...required, transferTo: 'u2' })).toBe(true);
  });

  it('keeps requiring a target after other failures', () => {
    const required = { transferRequired: true, transferTo: 'u2' };
    expect(afterDeleteFailure(required, problem('INVALID_TRANSFER_TARGET')).transferRequired).toBe(
      true,
    );
    expect(afterDeleteFailure(initial, problem('LAST_SUPER_ADMIN')).transferRequired).toBe(false);
    expect(afterDeleteFailure(initial, new TypeError('Failed to fetch')).transferRequired).toBe(
      false,
    );
  });
});
