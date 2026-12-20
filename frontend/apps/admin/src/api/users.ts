import type { components, operations } from '@agent-platform/api-client';
import type { CursorPage } from '@/composables/useCursorList';
import { api } from './client';
import { toCursorPage } from './page';
import type { RoleBrief } from './roles';

type Schemas = components['schemas'];

/**
 * 用户：groups 为直属部门，roles 为直接绑定的角色；locked 由后端按锁定截止时间算好；
 * is_super_admin 只看直接绑定（超级管理员只能绑给个人）。
 */
export type UserOut = Schemas['UserOut'];
export type UserStatus = Schemas['UserStatus'];
export type UserCreateIn = Schemas['UserCreateIn'];
/** initial_password 只在这一次响应里出现 */
export type UserCreatedOut = Schemas['UserCreatedOut'];
/** 只改传了的字段：email 传 null 为清空；group_ids 整体替换直属部门 */
export type UserUpdateIn = Schemas['UserUpdateIn'];
export type InitialPasswordOut = Schemas['InitialPasswordOut'];
/** 登录会话：current 表示就是发起本次请求的会话 */
export type SessionOut = Schemas['SessionOut'];
export type UserRolesOut = Schemas['UserRolesOut'];

/** 列表查询：q 模糊匹配用户名、姓名、邮箱；按部门筛选默认含下级部门；role_id 为直接绑定 */
export type UserListQuery = NonNullable<
  operations['list_users_endpoint_api_admin_v1_iam_users_get']['parameters']['query']
>;

type RawUserPage = Schemas['CursorPage_UserOut_'];

export const USERS_PATH = '/admin/v1/iam/users';

function userPath(userId: string, suffix = ''): string {
  return `${USERS_PATH}/${encodeURIComponent(userId)}${suffix}`;
}

/** 按创建时间倒序翻页，要 iam.user.read */
export async function listUsers(
  query: UserListQuery = {},
  signal?: AbortSignal,
): Promise<CursorPage<UserOut>> {
  const page = await api.request<RawUserPage>(USERS_PATH, { query, signal });
  return toCursorPage(page);
}

export function getUser(userId: string, signal?: AbortSignal): Promise<UserOut> {
  return api.request<UserOut>(userPath(userId), { signal });
}

/** 新建用户，返回只显示一次的初始密码（首次登录强制修改） */
export function createUser(body: UserCreateIn): Promise<UserCreatedOut> {
  return api.request<UserCreatedOut>(USERS_PATH, { method: 'POST', body });
}

/** 改姓名、邮箱或直属部门；不能改自己的部门 */
export function updateUser(userId: string, body: UserUpdateIn): Promise<UserOut> {
  return api.request<UserOut>(userPath(userId), { method: 'PATCH', body });
}

/** 停用并清掉他的全部会话 */
export function disableUser(userId: string): Promise<UserOut> {
  return api.request<UserOut>(userPath(userId, '/disable'), { method: 'POST' });
}

/** 启用，同时清零失败次数和锁定 */
export function enableUser(userId: string): Promise<UserOut> {
  return api.request<UserOut>(userPath(userId, '/enable'), { method: 'POST' });
}

export function unlockUser(userId: string): Promise<UserOut> {
  return api.request<UserOut>(userPath(userId, '/unlock'), { method: 'POST' });
}

/** 生成新初始密码（只显示一次）：强制改密、解锁、清掉全部会话 */
export function resetUserPassword(userId: string): Promise<InitialPasswordOut> {
  return api.request<InitialPasswordOut>(userPath(userId, '/reset-password'), { method: 'POST' });
}

/**
 * 删除用户。名下还有资源时必须带 transferTo（启用中的其他用户），
 * 否则 409 TRANSFER_REQUIRED，detail 里有各类资源的数量。
 */
export function deleteUser(userId: string, transferTo?: string): Promise<void> {
  return api.request<void>(userPath(userId), {
    method: 'DELETE',
    query: { transfer_to: transferTo },
  });
}

/** 要 iam.session.read；可以看自己的 */
export function listUserSessions(userId: string, signal?: AbortSignal): Promise<SessionOut[]> {
  return api.request<SessionOut[]>(userPath(userId, '/sessions'), { signal });
}

export function revokeUserSession(userId: string, sessionId: string): Promise<void> {
  return api.request<void>(userPath(userId, `/sessions/${encodeURIComponent(sessionId)}`), {
    method: 'DELETE',
  });
}

/** 全部下线；对自己操作时后端保留当前会话 */
export function revokeUserSessions(userId: string): Promise<void> {
  return api.request<void>(userPath(userId, '/sessions'), { method: 'DELETE' });
}

/**
 * 整体替换用户直接绑定的角色（要 iam.role.assign），返回替换后的角色。
 * 超级管理员角色只能由超级管理员授予或撤销；不能改自己的角色。
 */
export async function setUserRoles(userId: string, roleIds: string[]): Promise<RoleBrief[]> {
  const result = await api.request<UserRolesOut>(userPath(userId, '/roles'), {
    method: 'PUT',
    body: { role_ids: roleIds },
  });
  return result.roles;
}
