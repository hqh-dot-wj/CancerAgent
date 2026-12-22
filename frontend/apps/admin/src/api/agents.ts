import type { components, MetaResponse, operations } from '@agent-platform/api-client';
import type { CursorPage } from '@/composables/useCursorList';
import { api, requestWithMeta } from './client';
import { toCursorPage } from './page';

type Schemas = components['schemas'];

/*
 * 智能体、草稿、版本的接口（docs/design/agent-v1.md 第 8 节）。动作判断用 views/agents/tabs.ts 的 agentAllows。
 * 草稿、发布、回滚、覆盖草稿走 requestWithMeta：
 * - getDraft、saveDraft、restoreDraft 返回 { data, etag }：etag 是下次保存、发布要带的 If-Match；
 * - publishAgent、rollbackAgent 只返回响应体；400 GRAPH_INVALID 时用 problemIssues(error) 取出问题。
 * 412 ETAG_MISMATCH：草稿已被别人（或另一个标签页）保存过；428 PRECONDITION_REQUIRED：没带 If-Match。
 */

/** 智能体：my_actions 是当前登录人能做的动作；draft_updated_by 是最后编辑人（账号删了为 null） */
export type AgentOut = Schemas['AgentOut'];
export type AgentListItem = Schemas['AgentListItem'];
/** 对话型、任务型；创建后不能改 */
export type AgentKind = Schemas['AgentKind'];
export type AgentCreateIn = Schemas['AgentCreateIn'];
/** 只改传了的字段（名称、描述） */
export type AgentUpdateIn = Schemas['AgentUpdateIn'];
/** 当前版本的摘要；AgentOut.current_version 为 null 表示没发布过 */
export type AgentVersionBrief = Schemas['AgentVersionBrief'];
export type AgentVersionOut = Schemas['AgentVersionOut'];
/** 带 graph 和 shape：只读查看、对比用 */
export type AgentVersionDetailOut = Schemas['AgentVersionDetailOut'];
export type PublishIn = Schemas['PublishIn'];
/** 草稿：graph、revision、shape、issues、has_unpublished_changes、limit_bounds */
export type DraftOut = Schemas['DraftOut'];
/** 按发布的标准检查草稿的结果，不改数据 */
export type DraftIssuesOut = Schemas['DraftIssuesOut'];
/** draft 只查结构和存在性；publish 另查使用权 */
export type IssueScope = Schemas['IssueScope'];
/** 单节点试跑的表单按它生成（M2.2） */
export type NodeRefsOut = Schemas['NodeRefsOut'];
export type NodeRefOut = Schemas['NodeRefOut'];
/** 图上 limits 每一项的默认值和上限，按智能体类型给 */
export type LimitBounds = Schemas['LimitBounds'];
export type LimitBound = Schemas['LimitBound'];
/**
 * 当前版本的输入输出（agent-v1.md 第 28.4 节）：子流程的输入、output_fields 和智能体工具按它生成。
 * inputs 任务型是开始节点的输入、对话型是 query；outputs 任务型是结束节点的输出、对话型是 text。
 */
export type AgentIoOut = Schemas['AgentIoOut'];

/** 列表查询：q 按名称包含；action=use 只列自己能用的；published=true 只列发布过的 */
export type AgentListQuery = NonNullable<
  operations['list_agents_endpoint_api_admin_v1_agents_get']['parameters']['query']
>;

export const AGENTS_PATH = '/admin/v1/agents';

/** 智能体下的路径：agentPath(id, '/draft') → /admin/v1/agents/{id}/draft */
export function agentPath(agentId: string, suffix = ''): string {
  return `${AGENTS_PATH}/${encodeURIComponent(agentId)}${suffix}`;
}

function versionPath(agentId: string, versionId: string, suffix = ''): string {
  return agentPath(agentId, `/versions/${encodeURIComponent(versionId)}${suffix}`);
}

// ---------------------------------------------------------------- 智能体

/** 只要求登录，按可见范围过滤；新的在前 */
export async function listAgents(
  query: AgentListQuery = {},
  signal?: AbortSignal,
): Promise<CursorPage<AgentListItem>> {
  const page = await api.request<Schemas['CursorPage_AgentListItem_']>(AGENTS_PATH, {
    query,
    signal,
  });
  return toCursorPage(page);
}

/** 有任一动作就给（只有 agent.manage_any 也可以，my_actions 里没有 view）；一个也没有时 404 */
export function getAgent(agentId: string, signal?: AbortSignal): Promise<AgentOut> {
  return api.request<AgentOut>(agentPath(agentId), { signal });
}

/** 要 use；没有当前版本时 409 AGENT_NOT_PUBLISHED，看不到时 404 */
export function getAgentIo(agentId: string, signal?: AbortSignal): Promise<AgentIoOut> {
  return api.request<AgentIoOut>(agentPath(agentId, '/io-schema'), { signal });
}

/**
 * 要 agent.create；新建人是所有者，草稿是默认的简单形状。
 * idempotencyKey 在弹窗打开时生成一次，重复点击用同一个。
 */
export function createAgent(body: AgentCreateIn, idempotencyKey: string): Promise<AgentOut> {
  return api.request<AgentOut>(AGENTS_PATH, { method: 'POST', body, idempotencyKey });
}

/** 要 edit */
export function updateAgent(agentId: string, body: AgentUpdateIn): Promise<AgentOut> {
  return api.request<AgentOut>(agentPath(agentId), { method: 'PATCH', body });
}

/** 要 delete；软删除，之后的接口都返回 404 */
export async function deleteAgent(agentId: string): Promise<void> {
  await api.request<unknown>(agentPath(agentId), { method: 'DELETE' });
}

// ---------------------------------------------------------------- 草稿

/** 要 view */
export function getDraft(agentId: string, signal?: AbortSignal): Promise<MetaResponse<DraftOut>> {
  return requestWithMeta<DraftOut>(agentPath(agentId, '/draft'), { signal });
}

/**
 * 要 edit；etag 是最近一次读到或保存成功的值。图里的问题随响应返回，不阻止保存；
 * 节点 id 重复、超过数量上限时返回 400 GRAPH_INVALID。
 */
export function saveDraft(
  agentId: string,
  graph: Schemas['Graph'],
  etag: string | undefined,
): Promise<MetaResponse<DraftOut>> {
  const body: Schemas['DraftPutIn'] = { graph };
  return requestWithMeta<DraftOut>(agentPath(agentId, '/draft'), {
    method: 'PUT',
    body,
    ifMatch: etag,
  });
}

/** 要 edit；scope=publish 按发布的标准检查（含使用权），发布弹窗打开时调 */
export function getDraftIssues(
  agentId: string,
  scope: IssueScope = 'publish',
  signal?: AbortSignal,
): Promise<DraftIssuesOut> {
  return api.request<DraftIssuesOut>(agentPath(agentId, '/draft/issues'), {
    query: { scope },
    signal,
  });
}

/** 要 edit：这个节点用到的变量，按当前草稿算；节点不在草稿里时 404 AGENT_NODE_NOT_FOUND */
export function getNodeRefs(
  agentId: string,
  nodeId: string,
  signal?: AbortSignal,
): Promise<NodeRefsOut> {
  return api.request<NodeRefsOut>(
    agentPath(agentId, `/draft/nodes/${encodeURIComponent(nodeId)}/refs`),
    { signal },
  );
}

// ---------------------------------------------------------------- 发布与版本

/** 要 publish；etag 是草稿的。有 error 级问题时返回 400 GRAPH_INVALID（带 issues） */
export async function publishAgent(
  agentId: string,
  body: PublishIn,
  etag: string | undefined,
): Promise<AgentVersionOut> {
  const { data } = await requestWithMeta<AgentVersionOut>(agentPath(agentId, '/publish'), {
    method: 'POST',
    body,
    ifMatch: etag,
  });
  return data;
}

/**
 * 要 publish；只切换当前版本，不动草稿。目标版本引用的资源不在了、发布人失去权限时
 * 返回 400 GRAPH_INVALID，issues 指向目标版本的图；没发布过返回 409 AGENT_NOT_PUBLISHED。
 */
export async function rollbackAgent(agentId: string, versionId: string): Promise<AgentOut> {
  const body: Schemas['RollbackIn'] = { version_id: versionId };
  const { data } = await requestWithMeta<AgentOut>(agentPath(agentId, '/rollback'), {
    method: 'POST',
    body,
  });
  return data;
}

/** 要 view；新的在前 */
export async function listAgentVersions(
  agentId: string,
  cursor?: string,
  signal?: AbortSignal,
): Promise<CursorPage<AgentVersionOut>> {
  const page = await api.request<Schemas['CursorPage_AgentVersionOut_']>(
    agentPath(agentId, '/versions'),
    { query: { cursor }, signal },
  );
  return toCursorPage(page);
}

/** 要 view；graph 已升级到当前的 DSL 版本 */
export function getAgentVersion(
  agentId: string,
  versionId: string,
  signal?: AbortSignal,
): Promise<AgentVersionDetailOut> {
  return api.request<AgentVersionDetailOut>(versionPath(agentId, versionId), { signal });
}

/** 要 edit；用这个版本覆盖草稿，etag 是草稿的。返回新的草稿和 ETag */
export function restoreDraft(
  agentId: string,
  versionId: string,
  etag: string | undefined,
): Promise<MetaResponse<DraftOut>> {
  return requestWithMeta<DraftOut>(versionPath(agentId, versionId, '/restore-draft'), {
    method: 'POST',
    ifMatch: etag,
  });
}
