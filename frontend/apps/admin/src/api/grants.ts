import type { components } from '@agent-platform/api-client';
import { api } from './client';
import type { SubjectType } from './directory';

export type GrantListOut = components['schemas']['GrantListOut'];
export type GrantOut = components['schemas']['GrantOut'];
export type GrantIn = components['schemas']['GrantIn'];
/** 授权级别：1 查看、2 使用、3 编辑、4 管理、5 所有者（所有者只能转移，不能授予） */
export type GrantLevel = components['schemas']['Level'];
/** 可授权的资源类型：knowledge_base、agent、tool、model（tool、model 没有所有者） */
export type GrantResourceType = components['schemas']['ResourceType'];
export type UserBrief = components['schemas']['UserBrief'];

/** 要操作的资源 */
export interface ResourceKey {
  resourceType: GrantResourceType;
  resourceId: string;
}

/** 删除授权只需要主体的类型和 id；全员的 id 是 '*' */
export interface GrantSubjectRef {
  subject_type: SubjectType;
  subject_id: string;
}

function resourcePath(resource: ResourceKey): string {
  const type = encodeURIComponent(resource.resourceType);
  return `/admin/v1/iam/resources/${type}/${encodeURIComponent(resource.resourceId)}`;
}

/** 授权列表，以及当前登录人在这个资源上的 my_actions、可授级别（要 grant 动作） */
export function fetchGrants(resource: ResourceKey, signal?: AbortSignal): Promise<GrantListOut> {
  return api.request<GrantListOut>(`${resourcePath(resource)}/grants`, { signal });
}

/** 新增或修改一个主体的授权级别 */
export function setGrant(resource: ResourceKey, body: GrantIn): Promise<GrantOut> {
  return api.request<GrantOut>(`${resourcePath(resource)}/grants`, { method: 'PUT', body });
}

/** 删除一个主体的授权 */
export function removeGrant(resource: ResourceKey, subject: GrantSubjectRef): Promise<void> {
  const type = encodeURIComponent(subject.subject_type);
  const id = encodeURIComponent(subject.subject_id);
  return api.request<void>(`${resourcePath(resource)}/grants/${type}/${id}`, { method: 'DELETE' });
}

/** 转移所有者（要 transfer 动作）：原所有者保留「管理」级授权，新所有者原有的授权行删除 */
export function transferOwner(resource: ResourceKey, newOwnerId: string): Promise<void> {
  return api.request<void>(`${resourcePath(resource)}/transfer`, {
    method: 'POST',
    body: { new_owner_id: newOwnerId } satisfies components['schemas']['TransferIn'],
  });
}
