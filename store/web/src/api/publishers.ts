import { apiPath, request } from './http';
import type {
  ActiveStatus,
  CursorPage,
  InvitationCreated,
  MemberRole,
  Members,
  Namespace,
  Publisher,
  PublisherCreate,
  PublisherCreated,
  RevokeInput,
  RevokeResult,
} from './types';

/** 发布者、成员和命名空间（docs/design/store-v1.md 4.3） */

export interface PublisherQuery {
  q?: string;
  status?: ActiveStatus;
  cursor?: string;
  limit?: number;
}

export function listPublishers(query: PublisherQuery): Promise<CursorPage<Publisher>> {
  return request('/publishers', { query: { ...query } });
}

export function getPublisher(name: string): Promise<Publisher> {
  return request(apiPath`/publishers/${name}`);
}

export function createPublisher(input: PublisherCreate): Promise<PublisherCreated> {
  return request('/publishers', { method: 'POST', body: input });
}

export function setPublisherStatus(name: string, status: ActiveStatus): Promise<Publisher> {
  return request(apiPath`/publishers/${name}`, { method: 'PATCH', body: { status } });
}

export function revokePublisher(name: string, input: RevokeInput): Promise<RevokeResult> {
  return request(apiPath`/publishers/${name}/revoke`, { method: 'POST', body: input });
}

export function listMembers(name: string): Promise<Members> {
  return request(apiPath`/publishers/${name}/members`);
}

export function createInvitation(
  name: string,
  input: { email: string; role: MemberRole },
): Promise<InvitationCreated> {
  return request(apiPath`/publishers/${name}/invitations`, { method: 'POST', body: input });
}

export function deleteInvitation(name: string, invitationId: string): Promise<void> {
  return request(apiPath`/publishers/${name}/invitations/${invitationId}`, { method: 'DELETE' });
}

export function removeMember(name: string, accountId: string): Promise<void> {
  return request(apiPath`/publishers/${name}/members/${accountId}`, { method: 'DELETE' });
}

export function listNamespaces(name: string): Promise<Namespace[]> {
  return request(apiPath`/publishers/${name}/namespaces`);
}

/** owner 申领后要验证；仓库管理员分配的直接生效 */
export function claimNamespace(name: string, namespace: string): Promise<Namespace> {
  return request(apiPath`/publishers/${name}/namespaces`, { method: 'POST', body: { namespace } });
}

export function verifyNamespace(namespace: string): Promise<Namespace> {
  return request(apiPath`/namespaces/${namespace}/verify`, { method: 'POST' });
}

export function revokeNamespace(namespace: string): Promise<Namespace> {
  return request(apiPath`/namespaces/${namespace}`, { method: 'DELETE' });
}
