import type { components } from '@agent-platform/api-client';
import { api } from './client';

/**
 * 角色：permissions 已排序，超级管理员为空数组（按 is_system 显示「全部权限」）；
 * group_bindable 表示能否分配给部门。
 */
export type RoleOut = components['schemas']['RoleOut'];
export type RoleBrief = components['schemas']['RoleBrief'];
export type RoleCreateIn = components['schemas']['RoleCreateIn'];
/** 只改给出的字段；permissions 给出时整体替换 */
export type RoleUpdateIn = components['schemas']['RoleUpdateIn'];
/** 权限码目录的一项；group_bindable 表示含这个码的角色还能不能分配给部门 */
export type PermissionOut = components['schemas']['PermissionOut'];
/** 角色绑定：主体（用户或部门）、授权人（可空）、授权时间 */
export type BindingOut = components['schemas']['BindingOut'];
export type BindingIn = components['schemas']['BindingIn'];
/** 角色只能绑定给用户或部门，不能绑定给全员 */
export type BindingSubjectType = components['schemas']['BindingSubjectType'];

export const ROLES_PATH = '/admin/v1/iam/roles';
export const PERMISSIONS_PATH = '/admin/v1/iam/permissions';

/** 超级管理员角色的固定 id（后端 SUPER_ADMIN_ROLE_ID） */
export const SUPER_ADMIN_ROLE_ID = 'role_super_admin';

/** 角色名、描述的长度上限（后端 ROLE_NAME_MAX_LENGTH、ROLE_DESCRIPTION_MAX_LENGTH） */
export const ROLE_NAME_MAX_LENGTH = 64;
export const ROLE_DESCRIPTION_MAX_LENGTH = 255;

function roleUrl(roleId: string): string {
  return `${ROLES_PATH}/${encodeURIComponent(roleId)}`;
}

/** 全部角色，要 iam.role.read */
export function listRoles(signal?: AbortSignal): Promise<RoleOut[]> {
  return api.request<RoleOut[]>(ROLES_PATH, { signal });
}

/** 权限码目录（目录顺序），要 iam.role.read */
export function listPermissions(signal?: AbortSignal): Promise<PermissionOut[]> {
  return api.request<PermissionOut[]>(PERMISSIONS_PATH, { signal });
}

/** 新建角色；重名 409 ROLE_NAME_TAKEN，含自己没有的码 403 PRIVILEGE_ESCALATION */
export function createRole(input: RoleCreateIn): Promise<RoleOut> {
  return api.request<RoleOut>(ROLES_PATH, { method: 'POST', body: input });
}

/**
 * 改名、描述或整体替换权限码。系统角色 409 SYSTEM_ROLE_IMMUTABLE；
 * 已分配给部门时加入只能授予个人的码 409 GROUP_BINDING_CONFLICT；未知码 400 UNKNOWN_PERMISSION。
 */
export function updateRole(roleId: string, patch: RoleUpdateIn): Promise<RoleOut> {
  return api.request<RoleOut>(roleUrl(roleId), { method: 'PATCH', body: patch });
}

/** 删除角色，它的全部绑定一起删除 */
export function deleteRole(roleId: string): Promise<void> {
  return api.request<void>(roleUrl(roleId), { method: 'DELETE' });
}

/** 角色的全部绑定（不分页），要 iam.role.read */
export function listRoleBindings(roleId: string, signal?: AbortSignal): Promise<BindingOut[]> {
  return api.request<BindingOut[]>(`${roleUrl(roleId)}/bindings`, { signal });
}

/**
 * 把角色分配给用户或部门（已绑定时什么都不做）。超级管理员角色只能由超级管理员分配给用户
 * （403 SUPER_ADMIN_ONLY）；角色含只能授予个人的码时不能给部门（409 GROUP_BINDING_NOT_ALLOWED）。
 */
export function addRoleBinding(roleId: string, subject: BindingIn): Promise<void> {
  return api.request<void>(`${roleUrl(roleId)}/bindings`, { method: 'POST', body: subject });
}

/** 撤销绑定；撤销最后一个启用中的超级管理员时 409 LAST_SUPER_ADMIN */
export function removeRoleBinding(roleId: string, subject: BindingIn): Promise<void> {
  const type = encodeURIComponent(subject.subject_type);
  const id = encodeURIComponent(subject.subject_id);
  return api.request<void>(`${roleUrl(roleId)}/bindings/${type}/${id}`, { method: 'DELETE' });
}
