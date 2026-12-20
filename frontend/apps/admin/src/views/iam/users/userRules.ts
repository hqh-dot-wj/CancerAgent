import { problemCode } from '@agent-platform/api-client';
import { type RoleBrief, type RoleOut, SUPER_ADMIN_ROLE_ID } from '@/api/roles';
import type { SessionOut, UserOut } from '@/api/users';
import type { StatusTone } from '@/components/common/types';

/**
 * 用户页的业务规则（纯函数）。口径以后端为准：
 * app/iam/accounts.py（目标存在、不是自己、层级）、app/iam/user_service.py、
 * app/iam/role_service.py 的 set_user_roles。
 */

/** 当前登录人里规则要用到的部分 */
export interface Actor {
  userId: string | undefined;
  isSuperAdmin: boolean;
  permissions: ReadonlySet<string>;
}

export type UserStatusKey = 'active' | 'disabled' | 'locked';

export interface UserStatusTag {
  key: UserStatusKey;
  tone: StatusTone;
}

/** 主状态只出一个：已停用优先（启用时会一并解锁），其次已锁定，否则正常 */
export function userStatusTag(user: Pick<UserOut, 'status' | 'locked'>): UserStatusTag {
  if (user.status === 'disabled') {
    return { key: 'disabled', tone: 'info' };
  }
  if (user.locked) {
    return { key: 'locked', tone: 'warning' };
  }
  return { key: 'active', tone: 'success' };
}

/** 详情抽屉里各操作是否出现；功能权限码另由 <Can> 判断 */
export interface UserActionRules {
  editProfile: boolean;
  editGroups: boolean;
  editRoles: boolean;
  disable: boolean;
  enable: boolean;
  unlock: boolean;
  resetPassword: boolean;
  delete: boolean;
  sessions: boolean;
}

type RuleTarget = Pick<UserOut, 'id' | 'status' | 'locked' | 'is_super_admin'>;

/**
 * 后端一定会拒绝的操作直接不出现：
 * - 超级管理员只能由超级管理员管理（否则 403 TARGET_OUTRANKS_ACTOR）；其余「权限比你高」
 *   前端看不到对方的有效权限，交给后端拒绝；
 * - 不能对自己停用、删除、重置密码，不能改自己的部门和角色（403 SELF_MODIFICATION_FORBIDDEN）；
 *   可以改自己的姓名和邮箱、解锁自己、查看和下线自己的会话。
 * 停用和启用按状态二选一；解锁只对启用中的锁定账号出现（启用本身会一并解锁）。
 */
export function userActionRules(user: RuleTarget, actor: Actor): UserActionRules {
  const manageable = actor.isSuperAdmin || !user.is_super_admin;
  const other = manageable && user.id !== actor.userId;
  const active = user.status === 'active';
  return {
    editProfile: manageable,
    editGroups: other,
    editRoles: other,
    disable: other && active,
    enable: manageable && !active,
    unlock: manageable && active && user.locked,
    resetPassword: other,
    delete: other,
    sessions: manageable,
  };
}

export function isSuperAdminRole(role: Pick<RoleBrief, 'id'>): boolean {
  return role.id === SUPER_ADMIN_ROLE_ID;
}

/**
 * 能否授予或撤销这个角色：超级管理员角色只有超级管理员能动（SUPER_ADMIN_ONLY）；
 * 其余角色的权限码必须都在自己的权限里（PRIVILEGE_ESCALATION）。超级管理员不受限。
 */
export function canAssignRole(role: Pick<RoleOut, 'id' | 'permissions'>, actor: Actor): boolean {
  if (actor.isSuperAdmin) {
    return true;
  }
  if (isSuperAdminRole(role)) {
    return false;
  }
  return role.permissions.every((code) => actor.permissions.has(code));
}

/** 角色下拉的一项。disabled 的选项选不上；已选中的也删不掉（下拉框不给它关闭按钮） */
export interface RoleOption {
  id: string;
  name: string;
  isSystem: boolean;
  disabled: boolean;
}

/**
 * 角色下拉的选项：全部角色按列表顺序，再补上用户已绑定、但不在列表里的角色。
 * 补上的角色看不到权限码，只有超级管理员能撤销。
 */
export function roleOptions(
  roles: readonly RoleOut[],
  bound: readonly RoleBrief[],
  actor: Actor,
): RoleOption[] {
  const listed = new Set(roles.map((role) => role.id));
  const options = roles.map((role) => ({
    id: role.id,
    name: role.name,
    isSystem: role.is_system,
    disabled: !canAssignRole(role, actor),
  }));
  const extra = bound
    .filter((role) => !listed.has(role.id))
    .map((role) => ({
      id: role.id,
      name: role.name,
      isSystem: role.is_system,
      disabled: !actor.isSuperAdmin,
    }));
  return [...options, ...extra];
}

export type SuperAdminChange = 'grant' | 'revoke';

/** 这次改角色是否授予或撤销了超级管理员（要单独确认） */
export function superAdminChange(
  before: readonly string[],
  after: readonly string[],
): SuperAdminChange | undefined {
  const had = before.includes(SUPER_ADMIN_ROLE_ID);
  const will = after.includes(SUPER_ADMIN_ROLE_ID);
  if (had === will) {
    return undefined;
  }
  return will ? 'grant' : 'revoke';
}

/** PUT /users/{id}/roles 只回角色：并回用户，is_super_admin 跟着直接绑定的角色走 */
export function withRoles(user: UserOut, roles: RoleBrief[]): UserOut {
  return { ...user, roles, is_super_admin: roles.some(isSuperAdminRole) };
}

/** 重置密码只回新密码：按后端语义标成待改密、已解锁 */
export function afterPasswordReset(user: UserOut): UserOut {
  return { ...user, must_change_password: true, locked: false };
}

/** 当前会话不给单独下线（会把自己踢出去）；「全部下线」对自己也保留当前会话 */
export function canRevokeSession(session: Pick<SessionOut, 'current'>): boolean {
  return !session.current;
}

export function revocableCount(sessions: readonly Pick<SessionOut, 'current'>[]): number {
  return sessions.filter(canRevokeSession).length;
}

export const TRANSFER_REQUIRED = 'TRANSFER_REQUIRED';

export interface DeleteState {
  /** 后端回过 409 TRANSFER_REQUIRED：他名下还有资源 */
  transferRequired: boolean;
  transferTo: string | undefined;
}

/** 删除前转移对象可选；后端说名下还有资源之后，必须选了转移对象才能再提交 */
export function canSubmitDelete(state: DeleteState): boolean {
  return !state.transferRequired || Boolean(state.transferTo);
}

/** 删除失败后的状态：一旦要求转移就一直要求（名下资源不会因为重试而消失） */
export function afterDeleteFailure(state: DeleteState, error: unknown): DeleteState {
  return {
    ...state,
    transferRequired: state.transferRequired || problemCode(error) === TRANSFER_REQUIRED,
  };
}
