import type { components, operations } from '@agent-platform/api-client';
import { problemExtensions } from '@agent-platform/api-client';
import type { CursorPage } from '@/composables/useCursorList';
import { api, requestWithMeta } from './client';
import { toCursorPage } from './page';
import { TOOLS_PATH } from './toolBindings';
import { toolPath, type ToolOut } from './tools';

type Schemas = components['schemas'];

/*
 * 函数工具的管理接口（docs/design/executor-v1.md 10.2–10.7）。路径相对 /api/admin/v1。
 * 工具的通用接口（详情、改设置、启停、删除、引用、授权）沿用 api/tools.ts；函数工具上调 MCP 专有的
 * 接口（换连接、同步）是 409 TOOL_TYPE_MISMATCH。
 * - 看代码要 tool.manage：草稿、某个版本带代码；版本列表不带代码，tool.read 就能看；
 * - 两个 ETag：改草稿、发布带草稿的（FunctionDraftOut.etag），改工具级配置带工具的（ToolOut.etag）；
 * - 400 的 FUNCTION_SCHEMA_INVALID、FUNCTION_SIGNATURE_MISMATCH、FUNCTION_ARGUMENTS_INVALID、
 *   FUNCTION_CONFIG_INVALID 带 issues（每项 {path, message}，path 是相对请求体的 JSON Pointer），
 *   这几个接口走 requestWithMeta 保留扩展成员，用 schemaIssues(error) 取；
 * - analyze、试运行、发布要连 executor，连不上 503 EXECUTOR_UNAVAILABLE。
 * 错误码的文案在 locales/tools 的 errors 下。
 */

export type ToolType = Schemas['ToolType'];
export type FunctionCreateIn = Schemas['FunctionCreateIn'];
/** 整份替换草稿；不影响线上 */
export type FunctionDraftIn = Schemas['FunctionDraftIn'];
/** 草稿，含代码；operation_locked 为真时操作名不能再改 */
export type FunctionDraftOut = Schemas['FunctionDraftOut'];
export type FunctionAnalyzeOut = Schemas['FunctionAnalyzeOut'];
export type FunctionTestIn = Schemas['FunctionTestIn'];
export type FunctionTestOut = Schemas['FunctionTestOut'];
export type FunctionTestTarget = FunctionTestIn['target'];
export type FunctionPublishIn = Schemas['FunctionPublishIn'];
/** 版本列表的一行，不含代码 */
export type FunctionVersionItem = Schemas['FunctionVersionItem'];
/** 某个版本，含代码 */
export type FunctionVersionOut = Schemas['FunctionVersionOut'];
/** config 整份替换；secrets 里给了值的改掉，给 null 的清掉，没给的不动 */
export type FunctionConfigIn = Schemas['FunctionConfigIn'];
/** 一份配置：config_schema、非密钥的值、密钥的提示、缺的必填项 */
export type FunctionConfigOut = Schemas['FunctionConfigOut'];
/** ToolOut.function：当前版本和工具级的配置（per_binding 的工具 config 为空） */
export type FunctionToolOut = Schemas['FunctionToolOut'];
export type SchemaIssueOut = Schemas['SchemaIssueOut'];
export type StreamTextOut = Schemas['StreamTextOut'];
export type MemoryMb = FunctionDraftIn['memory_mb'];

type VersionQuery = NonNullable<
  operations['list_function_versions_endpoint_api_admin_v1_tools__tool_id__function_versions_get']['parameters']['query']
>;

function functionPath(toolId: string, suffix = ''): string {
  return toolPath(toolId, `/function${suffix}`);
}

function versionPath(toolId: string, versionId: string, suffix = ''): string {
  return functionPath(toolId, `/versions/${encodeURIComponent(versionId)}${suffix}`);
}

function isIssue(value: unknown): value is SchemaIssueOut {
  const item = value as Partial<SchemaIssueOut> | null;
  return typeof item?.path === 'string' && typeof item.message === 'string';
}

/** 400 带的 issues；不是这几种错误、或不是 requestWithMeta 抛的错误时为空数组 */
export function schemaIssues(error: unknown): SchemaIssueOut[] {
  const { issues } = problemExtensions(error);
  return Array.isArray(issues) ? issues.filter(isIssue) : [];
}

/** 建出工具和草稿（默认代码）；还没发布，不能调用。重名 409 TOOL_NAME_DUPLICATE */
export function createFunctionTool(
  body: FunctionCreateIn,
  idempotencyKey: string,
): Promise<ToolOut> {
  return api.request<ToolOut>(`${TOOLS_PATH}/functions`, { method: 'POST', body, idempotencyKey });
}

export function getFunctionDraft(toolId: string, signal?: AbortSignal): Promise<FunctionDraftOut> {
  return api.request<FunctionDraftOut>(functionPath(toolId), { signal });
}

/** If-Match 是草稿的 etag；发布过以后改操作名 400 FUNCTION_OPERATION_IMMUTABLE */
export async function updateFunctionDraft(
  draft: Pick<FunctionDraftOut, 'tool_id' | 'etag'>,
  body: FunctionDraftIn,
): Promise<FunctionDraftOut> {
  const { data } = await requestWithMeta<FunctionDraftOut>(functionPath(draft.tool_id), {
    method: 'PUT',
    body,
    ifMatch: draft.etag,
  });
  return data;
}

/** 分析编辑器里的代码（不用先保存）：导入出错 400 FUNCTION_ANALYZE_FAILED，detail 是「异常类型：消息」 */
export async function analyzeFunction(
  toolId: string,
  source: string,
  signal?: AbortSignal,
): Promise<FunctionAnalyzeOut> {
  const { data } = await requestWithMeta<FunctionAnalyzeOut>(functionPath(toolId, '/analyze'), {
    method: 'POST',
    body: { source },
    signal,
  });
  return data;
}

/** 在真实的沙箱里跑一次；用户代码出错、超时照常返回，结果里带错误码 */
export async function testFunction(
  toolId: string,
  body: FunctionTestIn,
  signal?: AbortSignal,
): Promise<FunctionTestOut> {
  const { data } = await requestWithMeta<FunctionTestOut>(functionPath(toolId, '/test'), {
    method: 'POST',
    body,
    signal,
  });
  return data;
}

/** If-Match 是草稿的 etag；草稿和当前版本相同时原样返回当前版本，不建新版本 */
export async function publishFunction(
  draft: Pick<FunctionDraftOut, 'tool_id' | 'etag'>,
  body: FunctionPublishIn,
): Promise<FunctionVersionOut> {
  const { data } = await requestWithMeta<FunctionVersionOut>(
    functionPath(draft.tool_id, '/publish'),
    { method: 'POST', body, ifMatch: draft.etag },
  );
  return data;
}

/** 新的在前 */
export async function listFunctionVersions(
  toolId: string,
  query: VersionQuery = {},
  signal?: AbortSignal,
): Promise<CursorPage<FunctionVersionItem>> {
  const page = await api.request<Schemas['CursorPage_FunctionVersionItem_']>(
    functionPath(toolId, '/versions'),
    { query, signal },
  );
  return toCursorPage(page);
}

export function getFunctionVersion(
  toolId: string,
  versionId: string,
  signal?: AbortSignal,
): Promise<FunctionVersionOut> {
  return api.request<FunctionVersionOut>(versionPath(toolId, versionId), { signal });
}

/** 回滚：所有绑定马上改用这个版本；已经是当前版本的原样返回 */
export function activateFunctionVersion(toolId: string, versionId: string): Promise<ToolOut> {
  return api.request<ToolOut>(versionPath(toolId, versionId, '/activate'), { method: 'POST' });
}

/** 工具级的配置和密钥，只给 shared 的工具；If-Match 是工具的 etag。密钥短于 8 个字符 400 SECRET_TOO_SHORT */
export async function updateFunctionConfig(
  tool: Pick<ToolOut, 'id' | 'etag'>,
  body: FunctionConfigIn,
): Promise<ToolOut> {
  const { data } = await requestWithMeta<ToolOut>(functionPath(tool.id, '/config'), {
    method: 'PUT',
    body,
    ifMatch: tool.etag,
  });
  return data;
}
