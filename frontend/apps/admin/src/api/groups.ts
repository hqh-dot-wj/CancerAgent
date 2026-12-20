import type { components, operations } from '@agent-platform/api-client';
import type { CursorPage } from '@/composables/useCursorList';
import { api } from './client';
import { toCursorPage } from './page';

/** 部门：member_count 为直属成员数（不含下级部门） */
export type GroupOut = components['schemas']['GroupOut'];
export type GroupCreateIn = components['schemas']['GroupCreateIn'];
/** 只改给出的字段；parent_id 显式传 null 表示移到顶层，不传表示不移动 */
export type GroupUpdateIn = components['schemas']['GroupUpdateIn'];
/** 部门成员：用户的姓名、用户名与状态 */
export type MemberOut = components['schemas']['MemberOut'];
export type MembersAddIn = components['schemas']['MembersAddIn'];
type RawMemberPage = components['schemas']['CursorPage_MemberOut_'];
/** 成员列表的查询参数：q、include_descendants（默认 false，只看直属成员）、cursor、limit */
export type GroupMembersQuery = NonNullable<
  operations['list_group_members_endpoint_api_admin_v1_iam_groups__group_id__members_get']['parameters']['query']
>;

export const GROUPS_PATH = '/admin/v1/iam/groups';

/** 一次最多添加的成员数（后端 MembersAddIn 的 MEMBERS_ADD_MAX） */
export const GROUP_MEMBERS_ADD_MAX = 200;
/** 部门名称长度上限（后端 GROUP_NAME_MAX_LENGTH） */
export const GROUP_NAME_MAX_LENGTH = 128;
/** 排序值的绝对值上限（后端 SORT_ORDER_LIMIT），越小越靠前 */
export const GROUP_SORT_ORDER_LIMIT = 1_000_000;

function groupUrl(groupId: string): string {
  return `${GROUPS_PATH}/${encodeURIComponent(groupId)}`;
}

/** 全部部门（前端建树），要 iam.group.read */
export function listGroups(signal?: AbortSignal): Promise<GroupOut[]> {
  return api.request<GroupOut[]>(GROUPS_PATH, { signal });
}

/** 新建部门；同级重名 409 GROUP_NAME_TAKEN，上级不存在 404 GROUP_NOT_FOUND */
export function createGroup(input: GroupCreateIn): Promise<GroupOut> {
  return api.request<GroupOut>(GROUPS_PATH, { method: 'POST', body: input });
}

/** 改名、改排序、移动；移到自己或下级下面 409 GROUP_CYCLE */
export function updateGroup(groupId: string, patch: GroupUpdateIn): Promise<GroupOut> {
  return api.request<GroupOut>(groupUrl(groupId), { method: 'PATCH', body: patch });
}

/**
 * 删除部门：有下级部门或直属成员时 409 GROUP_NOT_EMPTY；
 * 成功时后端同一事务删掉授给它的角色绑定和资源授权。
 */
export function deleteGroup(groupId: string): Promise<void> {
  return api.request<void>(groupUrl(groupId), { method: 'DELETE' });
}

/** 部门成员，按用户创建时间倒序翻页；要 iam.group.read */
export async function listGroupMembers(
  groupId: string,
  query: GroupMembersQuery = {},
  signal?: AbortSignal,
): Promise<CursorPage<MemberOut>> {
  const url = `${groupUrl(groupId)}/members`;
  return toCursorPage(await api.request<RawMemberPage>(url, { query, signal }));
}

/**
 * 加入直属成员（1–GROUP_MEMBERS_ADD_MAX 个）：已在部门里的忽略；
 * 有不存在的用户时整批 400 USER_NOT_FOUND；含自己时 403 SELF_MODIFICATION_FORBIDDEN。
 */
export function addGroupMembers(groupId: string, userIds: string[]): Promise<void> {
  const body: MembersAddIn = { user_ids: userIds };
  return api.request<void>(`${groupUrl(groupId)}/members`, { method: 'POST', body });
}

/** 移出直属成员；不是直属成员 404 MEMBER_NOT_FOUND，移出自己 403 SELF_MODIFICATION_FORBIDDEN */
export function removeGroupMember(groupId: string, userId: string): Promise<void> {
  const url = `${groupUrl(groupId)}/members/${encodeURIComponent(userId)}`;
  return api.request<void>(url, { method: 'DELETE' });
}
