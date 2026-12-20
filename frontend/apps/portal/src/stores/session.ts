import { defineSessionStore } from '@agent-platform/auth';
import { authApi } from '@/api/auth';

/** 当前登录人（me、mustChangePassword、has(code) 等），见 @agent-platform/auth 的 defineSessionStore */
export const useSessionStore = defineSessionStore(authApi, { id: 'portal-session' });

export type SessionStore = ReturnType<typeof useSessionStore>;
