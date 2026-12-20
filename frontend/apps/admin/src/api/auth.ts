import { createSessionApi } from '@agent-platform/auth';
import { api } from './client';

/**
 * 登录相关接口（/api/auth/v1），注入给 @agent-platform/auth 的会话 store。
 * me() 未登录（401）返回 null，其余错误照常抛出。
 */
export const authApi = createSessionApi(api);
