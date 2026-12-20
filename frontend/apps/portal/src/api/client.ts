import { type ApiClientConfig, createApiClient } from '@agent-platform/api-client';
import { createAuthStatusRelay } from '@agent-platform/auth';

/**
 * 接口 401 / 403 的回调由 plugins/auth.ts 装配时接上（会话过期跳登录、403 刷新 /me）；
 * 装配之前或测试里收到的 401 / 403 什么也不做。
 */
const statusRelay = createAuthStatusRelay();

export const bindAuthStatusHandlers = statusRelay.bind;

const config: ApiClientConfig = {
  baseUrl: import.meta.env.VITE_API_BASE_URL || '/api',
  // 每次调用时取 fetch，测试里 stub 全局 fetch 才能生效
  fetchImpl: (input, init) => globalThis.fetch(input, init),
  onUnauthorized: statusRelay.onUnauthorized,
  onForbidden: statusRelay.onForbidden,
};

export const api = createApiClient(config);
