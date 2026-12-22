import {
  type ApiClientConfig,
  createApiClient,
  createDownloader,
  createMetaClient,
} from '@agent-platform/api-client';
import { createAuthStatusRelay } from '@agent-platform/auth';

// 401 / 403 的处理由 plugins/auth.ts 绑定，避免这里反向依赖 store 和 router
const statusRelay = createAuthStatusRelay();

/** 绑定（或传 undefined 解绑）接口 401 / 403 的处理函数 */
export const bindAuthStatusHandlers = statusRelay.bind;

const config: ApiClientConfig = {
  baseUrl: import.meta.env.VITE_API_BASE_URL || '/api',
  // 每次调用时再取全局 fetch，测试可以替换
  fetchImpl: (input, init) => globalThis.fetch(input, init),
  onUnauthorized: statusRelay.onUnauthorized,
  onForbidden: statusRelay.onForbidden,
};

/**
 * 下面几个客户端共用的配置。不经它们、自己发请求的地方（如 chat-ui 的事件流）用它取基址和 fetch，
 * 失败时用 api-client 的 problemError(response, apiConfig) 解析，401 / 403 走同一套会话处理。
 */
export const apiConfig: Readonly<ApiClientConfig> = config;

/**
 * 管理后台的接口客户端。路径相对 VITE_API_BASE_URL（默认 /api）：
 * api.request<CursorPage<UserOut>>('/admin/v1/iam/users', { query: { q, cursor } })。
 * 自动带 Cookie 与 X-Requested-With；错误抛 ProblemDetailError。
 */
export const api = createApiClient(config);

/**
 * 下载文件（配置与 api 相同）：返回 Blob 与 Content-Disposition 里的文件名，
 * 再用 @agent-platform/api-client 的 saveBlob 存盘。
 */
export const { download } = createDownloader(config);

/**
 * 要读响应头 ETag、要保留 problem 扩展成员的请求（配置与 api 相同）：返回 { data, etag }；
 * 失败时抛 ProblemExtensionsError，400 GRAPH_INVALID 的问题用 problemIssues(error) 取。
 */
export const { requestWithMeta } = createMetaClient(config);
