import { defineSessionStore } from '@agent-platform/auth';
import { authApi } from '@/api/auth';

/**
 * 当前登录人：me、permissions、isSuperAdmin、mustChangePassword、has(code) 等，
 * 见 @agent-platform/auth 的 defineSessionStore。页面里控制按钮优先用 <Can perm>。
 */
export const useSessionStore = defineSessionStore(authApi, { id: 'admin-session' });

export type SessionStore = ReturnType<typeof useSessionStore>;
