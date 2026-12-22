import type { components, operations } from '@agent-platform/api-client';
import type { CursorPage } from '@/composables/useCursorList';
import { api, requestWithMeta } from './client';
import { toCursorPage } from './page';
import { TOOLS_PATH } from './toolBindings';

type Schemas = components['schemas'];

/*
 * 工具中心的管理接口（docs/design/toolhub-v1.md 第 9.2 节「工具」「白名单」）：工具、操作目录、复核、白名单。
 * 智能体页面用的绑定、HTTP 凭据、目标检查在 api/toolBindings.ts。
 * - 读要 tool.read，写要 tool.manage；目录（catalog）和单个操作的详情也要 tool.manage；
 * - 修改带 If-Match（取响应体的 etag），412 是被别人改过；新建带 Idempotency-Key（弹窗打开时生成一次）；
 * - 删除工具时它的绑定还被线上版本引用：409 TOOL_IN_USE，扩展成员 references 用 problemExtensions 取；
 * - 连不上 MCP 服务（注册、换连接、手动同步）：502 MCP_CONNECT_FAILED，detail 是脱敏后的原因。
 * 错误码的文案在 locales/tools 的 errors 下。
 */

/** 列表的一项：地址只有源（server_origin） */
export type ToolListItem = Schemas['ToolListItem'];
/** 详情：地址只有脱敏后的 server_url_hint，凭据只有 auth.hint */
export type ToolOut = Schemas['ToolOut'];
/** 停用的响应另带受影响的智能体数 */
export type ToolDisabledOut = Schemas['ToolDisabledOut'];
export type ToolCreateIn = Schemas['ToolCreateIn'];
/** 不传的字段不改；description 传 null 清空 */
export type ToolUpdateIn = Schemas['ToolUpdateIn'];
/** 换地址或凭据，至少给一项 */
export type ToolConnectionIn = Schemas['ToolConnectionIn'];
/** 认证：{kind: none}、{kind: bearer, token}、{kind: headers, headers: [{name, value}]} */
export type ToolAuthIn = Schemas['ConnectionTestIn']['auth'];
export type ToolAuthOut = Schemas['ToolAuthOut'];
export type AuthKind = Schemas['AuthKind'];
/** shared：所有绑定共用工具级凭据；per_binding：每个绑定自带 */
export type CredentialMode = Schemas['CredentialMode'];
export type ToolStatus = Schemas['ToolStatus'];
export type SyncStatus = Schemas['SyncStatus'];
export type ToolSyncOut = Schemas['ToolSyncOut'];
/** 引用页签的一行：一个绑定 */
export type ToolReferenceOut = Schemas['ToolReferenceOut'];
export type ConnectionTestIn = Schemas['ConnectionTestIn'];
export type ConnectionTestOut = Schemas['ConnectionTestOut'];
/** 连接测试列出的操作；side_effect 是按 annotations 给的初始值 */
export type OperationPreviewOut = Schemas['OperationPreviewOut'];
export type OperationChoiceIn = Schemas['OperationChoiceIn'];
export type OperationAnnotationsOut = Schemas['OperationAnnotationsOut'];
/** 目录的一项：含待复核、已移除、已停用的，字段取自当前定义 */
export type CatalogOperationOut = Schemas['CatalogOperationOut'];
/** 复核抽屉：当前定义和已复核定义；复核时把 current_hash 作为 definition_hash 提交 */
export type OperationDetailOut = Schemas['OperationDetailOut'];
export type OperationDefinitionOut = Schemas['OperationDefinitionOut'];
export type OperationUpdateIn = Schemas['OperationUpdateIn'];
export type OperationApproveIn = Schemas['OperationApproveIn'];
export type ReviewStatus = Schemas['ReviewStatus'];
/** 同步、连接测试的提示：{code, params} */
export type ToolhubWarning = Schemas['ToolhubWarning'];
export type WarningCode = Schemas['WarningCode'];
export type EgressRuleOut = Schemas['EgressRuleOut'];
export type EgressRuleCreateIn = Schemas['EgressRuleCreateIn'];
/** 不传的字段不改；note 传 null 清空，port 传 null 改回按协议取默认端口 */
export type EgressRuleUpdateIn = Schemas['EgressRuleUpdateIn'];
export type EgressScheme = Schemas['EgressScheme'];

/** 列表查询：q 按名称包含、status 按状态；action=use 的列表在 toolBindings.ts 的 listUsableTools */
export type ToolListQuery = Omit<
  NonNullable<operations['list_tools_endpoint_api_admin_v1_tools_get']['parameters']['query']>,
  'action'
>;

export const EGRESS_RULES_PATH = '/admin/v1/egress-rules';

/** 工具下的路径：toolPath(id, '/sync') → /admin/v1/tools/{id}/sync */
export function toolPath(toolId: string, suffix = ''): string {
  return `${TOOLS_PATH}/${encodeURIComponent(toolId)}${suffix}`;
}

/** 操作按名字寻址（名字可以含「.」，不会是「.」「..」） */
function operationPath(toolId: string, name: string, suffix = ''): string {
  return toolPath(toolId, `/operations/${encodeURIComponent(name)}${suffix}`);
}

function rulePath(ruleId: string): string {
  return `${EGRESS_RULES_PATH}/${encodeURIComponent(ruleId)}`;
}

// ---------------------------------------------------------------- 工具

export async function listTools(
  query: ToolListQuery = {},
  signal?: AbortSignal,
): Promise<CursorPage<ToolListItem>> {
  const page = await api.request<Schemas['CursorPage_ToolListItem_']>(TOOLS_PATH, {
    query,
    signal,
  });
  return toCursorPage(page);
}

export function getTool(toolId: string, signal?: AbortSignal): Promise<ToolOut> {
  return api.request<ToolOut>(toolPath(toolId), { signal });
}

/** 不落库，整体超时 15 秒：返回协议版本、服务信息和操作预览 */
export function testToolConnection(
  body: ConnectionTestIn,
  signal?: AbortSignal,
): Promise<ConnectionTestOut> {
  return api.request<ConnectionTestOut>(`${TOOLS_PATH}/test-connection`, {
    method: 'POST',
    body,
    signal,
  });
}

/** 服务端重新取一次列表：哈希和请求里一致的按选择直接复核通过，其余记为待复核 */
export function createTool(body: ToolCreateIn, idempotencyKey: string): Promise<ToolOut> {
  return api.request<ToolOut>(TOOLS_PATH, { method: 'POST', body, idempotencyKey });
}

export function updateTool(
  tool: Pick<ToolOut, 'id' | 'etag'>,
  body: ToolUpdateIn,
): Promise<ToolOut> {
  return api.request<ToolOut>(toolPath(tool.id), { method: 'PATCH', body, ifMatch: tool.etag });
}

/** 保存前后端先连一次，成功后立刻同步 */
export function updateToolConnection(
  tool: Pick<ToolOut, 'id' | 'etag'>,
  body: ToolConnectionIn,
): Promise<ToolOut> {
  return api.request<ToolOut>(toolPath(tool.id, '/connection'), {
    method: 'PUT',
    body,
    ifMatch: tool.etag,
  });
}

/** 已吊销的不能启用（409 TOOL_REVOKED） */
export function enableTool(toolId: string): Promise<ToolOut> {
  return api.request<ToolOut>(toolPath(toolId, '/enable'), { method: 'POST' });
}

export function disableTool(toolId: string): Promise<ToolDisabledOut> {
  return api.request<ToolDisabledOut>(toolPath(toolId, '/disable'), { method: 'POST' });
}

/** 连同绑定、授权一起删；被引用时的 409 TOOL_IN_USE 保留扩展成员 references */
export async function deleteTool(toolId: string): Promise<void> {
  await requestWithMeta<unknown>(toolPath(toolId), { method: 'DELETE' });
}

/** 手动同步：新增、变更、移除的操作名 */
export function syncTool(toolId: string): Promise<ToolSyncOut> {
  return api.request<ToolSyncOut>(toolPath(toolId, '/sync'), { method: 'POST' });
}

/** 工具的每个绑定一行：智能体、别名、当前线上版本是否在用 */
export function listToolReferences(
  toolId: string,
  signal?: AbortSignal,
): Promise<ToolReferenceOut[]> {
  return api.request<ToolReferenceOut[]>(toolPath(toolId, '/references'), { signal });
}

// ---------------------------------------------------------------- 操作目录与复核

/** 要 tool.manage：全部操作，按服务返回的顺序 */
export function listToolCatalog(
  toolId: string,
  signal?: AbortSignal,
): Promise<CatalogOperationOut[]> {
  return api.request<CatalogOperationOut[]>(toolPath(toolId, '/catalog'), { signal });
}

/** 要 tool.manage：当前定义和已复核定义 */
export function getToolOperation(
  toolId: string,
  name: string,
  signal?: AbortSignal,
): Promise<OperationDetailOut> {
  return api.request<OperationDetailOut>(operationPath(toolId, name), { signal });
}

/** 改副作用或启停；不带 If-Match（操作没有版本号） */
export function updateToolOperation(
  toolId: string,
  name: string,
  body: OperationUpdateIn,
): Promise<CatalogOperationOut> {
  return api.request<CatalogOperationOut>(operationPath(toolId, name), {
    method: 'PATCH',
    body,
  });
}

/** definition_hash 不是当前定义的：409 OPERATION_CHANGED */
export function approveToolOperation(
  toolId: string,
  name: string,
  body: OperationApproveIn,
): Promise<CatalogOperationOut> {
  return api.request<CatalogOperationOut>(operationPath(toolId, name, '/approve'), {
    method: 'POST',
    body,
  });
}

// ---------------------------------------------------------------- 出网白名单

/** 全部规则，不分页，最多 500 条 */
export function listEgressRules(signal?: AbortSignal): Promise<EgressRuleOut[]> {
  return api.request<EgressRuleOut[]>(EGRESS_RULES_PATH, { signal });
}

export function createEgressRule(
  body: EgressRuleCreateIn,
  idempotencyKey: string,
): Promise<EgressRuleOut> {
  return api.request<EgressRuleOut>(EGRESS_RULES_PATH, { method: 'POST', body, idempotencyKey });
}

export function updateEgressRule(
  rule: Pick<EgressRuleOut, 'id' | 'etag'>,
  body: EgressRuleUpdateIn,
): Promise<EgressRuleOut> {
  return api.request<EgressRuleOut>(rulePath(rule.id), {
    method: 'PATCH',
    body,
    ifMatch: rule.etag,
  });
}

export async function deleteEgressRule(ruleId: string): Promise<void> {
  await api.request<unknown>(rulePath(ruleId), { method: 'DELETE' });
}
