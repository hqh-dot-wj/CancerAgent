import type { components } from '@agent-platform/api-client';
import { api } from './client';

/** 授权主体类型：user / group / everyone（后端 app/iam/permissions.py 的 SubjectType） */
export type SubjectType = components['schemas']['SubjectType'];

/** 选人只能搜用户和部门；「全员」由前端在有权限时自己加 */
export type SearchableSubjectType = Exclude<SubjectType, 'everyone'>;

/**
 * 授权主体的展示信息：detail 对用户是用户名，对部门是上级路径（如「研发中心 / 平台部」），
 * 顶层部门和全员为空。
 */
export type SubjectOut = components['schemas']['SubjectOut'];

export type DirectorySearchQuery = {
  q: string;
  /** 只搜一类；不传时用户和部门一起搜 */
  type?: SearchableSubjectType;
};

const DIRECTORY_SEARCH_PATH = '/admin/v1/iam/directory/search';

/** 按姓名、用户名或部门名搜启用中的用户和部门（要 iam.directory.read） */
export function searchDirectory(
  query: DirectorySearchQuery,
  signal?: AbortSignal,
): Promise<SubjectOut[]> {
  return api.request<SubjectOut[]>(DIRECTORY_SEARCH_PATH, { query, signal });
}

/** 按 id 查到的用户：只有姓名、用户名、状态，不含邮箱 */
export type UserNameOut = components['schemas']['UserNameOut'];

/** 一次最多查的 id 数（后端 DIRECTORY_RESOLVE_MAX） */
export const USER_NAMES_BATCH_MAX = 100;

const DIRECTORY_USERS_PATH = '/admin/v1/iam/directory/users';

/** 只要求登录；查不到的 id（含已删除的用户）不在结果里。界面上用 useUserNames，不直接调 */
export function resolveUserNames(ids: string[], signal?: AbortSignal): Promise<UserNameOut[]> {
  return api.request<UserNameOut[]>(DIRECTORY_USERS_PATH, { query: { ids }, signal });
}
