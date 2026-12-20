import { type ApiClient, ProblemDetailError } from '@agent-platform/api-client';
import type { SessionApi, SessionMe } from './types';

/** 登录接口的路径前缀，相对 api client 的 baseUrl（两个应用都是 /api） */
export const AUTH_API_PREFIX = '/auth/v1';

const HTTP_UNAUTHORIZED = 401;

function isUnauthenticated(error: unknown): boolean {
  return error instanceof ProblemDetailError && error.problem.status === HTTP_UNAUTHORIZED;
}

/**
 * 基于应用的 api client 实现 SessionApi（/api/auth/v1 的 me、login、logout、password），
 * 注入给 defineSessionStore。me() 遇到 401 返回 null，其余错误照常抛出。
 */
export function createSessionApi(
  client: Pick<ApiClient, 'request'>,
  prefix: string = AUTH_API_PREFIX,
): SessionApi {
  return {
    async me() {
      try {
        return await client.request<SessionMe>(`${prefix}/me`);
      } catch (error) {
        if (isUnauthenticated(error)) {
          return null;
        }
        throw error;
      }
    },
    login: (input) => client.request<SessionMe>(`${prefix}/login`, { method: 'POST', body: input }),
    logout: () => client.request<void>(`${prefix}/logout`, { method: 'POST' }),
    changePassword: (input) =>
      client.request<void>(`${prefix}/password`, { method: 'POST', body: input }),
  };
}
