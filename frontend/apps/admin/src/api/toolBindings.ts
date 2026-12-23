import type { components, operations } from '@agent-platform/api-client';
import type { CursorPage } from '@/composables/useCursorList';
import { agentPath } from './agents';
import { api, requestWithMeta } from './client';
import { toCursorPage } from './page';

type Schemas = components['schemas'];

/*
 * 智能体页面里的工具绑定、HTTP 凭据和目标检查（docs/design/toolhub-v1.md 9.2，
 * admin-agent-v1.md 4.4「工具绑定」「HTTP 凭据」）。接口归 toolhub，挂在 /agents/{id}/… 下：
 * - 列表要智能体 view，增删改要 edit；新建绑定还要对工具有 use（没有时 403 TOOL_NOT_USABLE）；
 * - 修改带 If-Match（取列表项的 etag），412 是被别人改过；新建带 Idempotency-Key（弹窗打开时生成一次）；
 * - 删除时线上版本还在用：409 TOOL_BINDING_IN_USE、CREDENTIAL_IN_USE，扩展成员 references 列出引用；
 * - 新建、修改走 requestWithMeta 保留扩展成员：函数工具的配置不合规时 400 FUNCTION_CONFIG_INVALID 带
 *   issues（路径相对请求体，如 /config_override/config/base_url），用 schemaIssues(error) 取。
 * 错误码的文案在 locales/tools 的 errors 下。
 */

export type ToolBindingOut = Schemas['ToolBindingOut'];
export type BindingOperationOut = Schemas['BindingOperationOut'];
export type ToolBindingCreateIn = Schemas['ToolBindingCreateIn'];
export type ToolBindingUpdateIn = Schemas['ToolBindingUpdateIn'];
export type ToolUsableItem = Schemas['ToolUsableItem'];
export type ToolOperationOut = Schemas['ToolOperationOut'];
export type HttpCredentialOut = Schemas['HttpCredentialOut'];
export type HttpCredentialCreateIn = NonNullable<
  operations['create_credential_endpoint_api_admin_v1_agents__agent_id__http_credentials_post']['requestBody']
>['content']['application/json'];
export type HttpCredentialUpdateIn = Schemas['HttpCredentialUpdateIn'];
export type HttpTargetCheckIn = Schemas['HttpTargetCheckIn'];
export type HttpTargetCheckOut = Schemas['HttpTargetCheckOut'];

export type UsableToolQuery = Omit<
  NonNullable<operations['list_tools_endpoint_api_admin_v1_tools_get']['parameters']['query']>,
  'action'
>;

export const TOOLS_PATH = '/admin/v1/tools';

// ---------------------------------------------------------------- 可用的工具

/** 有「使用」授权的工具（action=use），只要登录；绑定弹窗的第一步 */
export async function listUsableTools(
  query: UsableToolQuery = {},
  signal?: AbortSignal,
): Promise<CursorPage<ToolUsableItem>> {
  const page = await api.request<Schemas['CursorPage_ToolUsableItem_']>(TOOLS_PATH, {
    query: { ...query, action: 'use' },
    signal,
  });
  return toCursorPage(page);
}

/** 工具里可以绑的操作（已复核、没停用的）；要 tool.read 或对工具有 use */
export function listToolOperations(
  toolId: string,
  signal?: AbortSignal,
): Promise<ToolOperationOut[]> {
  const path = `${TOOLS_PATH}/${encodeURIComponent(toolId)}/operations`;
  return api.request<ToolOperationOut[]>(path, { signal });
}

// ---------------------------------------------------------------- 绑定

function bindingPath(agentId: string, bindingId?: string): string {
  const suffix = bindingId === undefined ? '' : `/${encodeURIComponent(bindingId)}`;
  return agentPath(agentId, `/tool-bindings${suffix}`);
}

/** 这个智能体的全部绑定，每项带启用的操作（含输入输出结构、函数名、能不能用） */
export function listToolBindings(agentId: string, signal?: AbortSignal): Promise<ToolBindingOut[]> {
  return api.request<ToolBindingOut[]>(bindingPath(agentId), { signal });
}

export async function createToolBinding(
  agentId: string,
  body: ToolBindingCreateIn,
  idempotencyKey: string,
): Promise<ToolBindingOut> {
  const { data } = await requestWithMeta<ToolBindingOut>(bindingPath(agentId), {
    method: 'POST',
    body,
    idempotencyKey,
  });
  return data;
}

/** 别名和工具创建后不能改；etag 取列表项的 */
export async function updateToolBinding(
  agentId: string,
  binding: Pick<ToolBindingOut, 'id' | 'etag'>,
  body: ToolBindingUpdateIn,
): Promise<ToolBindingOut> {
  const { data } = await requestWithMeta<ToolBindingOut>(bindingPath(agentId, binding.id), {
    method: 'PATCH',
    body,
    ifMatch: binding.etag,
  });
  return data;
}

export async function deleteToolBinding(agentId: string, bindingId: string): Promise<void> {
  await api.request<unknown>(bindingPath(agentId, bindingId), { method: 'DELETE' });
}

// ---------------------------------------------------------------- HTTP 凭据

function credentialPath(agentId: string, credentialId?: string): string {
  const suffix = credentialId === undefined ? '' : `/${encodeURIComponent(credentialId)}`;
  return agentPath(agentId, `/http-credentials${suffix}`);
}

/** 密钥只写不读：列表只有脱敏提示 hint */
export function listHttpCredentials(
  agentId: string,
  signal?: AbortSignal,
): Promise<HttpCredentialOut[]> {
  return api.request<HttpCredentialOut[]>(credentialPath(agentId), { signal });
}

export function createHttpCredential(
  agentId: string,
  body: HttpCredentialCreateIn,
  idempotencyKey: string,
): Promise<HttpCredentialOut> {
  return api.request<HttpCredentialOut>(credentialPath(agentId), {
    method: 'POST',
    body,
    idempotencyKey,
  });
}

/** 类型创建后不能改；不带 secret 时密钥不变 */
export function updateHttpCredential(
  agentId: string,
  credential: Pick<HttpCredentialOut, 'id' | 'etag'>,
  body: HttpCredentialUpdateIn,
): Promise<HttpCredentialOut> {
  return api.request<HttpCredentialOut>(credentialPath(agentId, credential.id), {
    method: 'PATCH',
    body,
    ifMatch: credential.etag,
  });
}

export async function deleteHttpCredential(agentId: string, credentialId: string): Promise<void> {
  await api.request<unknown>(credentialPath(agentId, credentialId), { method: 'DELETE' });
}

// ---------------------------------------------------------------- 目标检查

/**
 * HTTP 请求节点的地址失焦、换凭据时调：url 是地址模板在第一个占位符之前的部分。
 * 不放行时 allowed 为假，code 是 HTTP_TARGET_NOT_ALLOWED、CREDENTIAL_NOT_FOUND 或 CREDENTIAL_ORIGIN_MISMATCH。
 */
export function checkHttpTarget(
  agentId: string,
  body: HttpTargetCheckIn,
  signal?: AbortSignal,
): Promise<HttpTargetCheckOut> {
  return api.request<HttpTargetCheckOut>(agentPath(agentId, '/http-targets/check'), {
    method: 'POST',
    body,
    signal,
  });
}
