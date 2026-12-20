/**
 * 前后台共用的登录会话、路由守卫与权限判断（不依赖 Element Plus）。
 * 应用装配：createSessionApi(api) → defineSessionStore → installAuth(app, router, …)。
 */

export { AUTH_API_PREFIX, createSessionApi } from './api';
export {
  Can,
  SESSION_INJECTION_KEY,
  createAuthPlugin,
  useCan,
  type CanApi,
  type CanRule,
} from './can';
export { FOCUS_REFRESH_INTERVAL_MS, installFocusRefresh, type FocusRefreshOptions } from './focus';
export { installAuthGuard, isRouteAllowed, type AuthGuardOptions } from './guard';
export { filterMenuRoutes, firstMenuPath, joinRoutePath, type MenuRouteLike } from './menu';
export {
  DEFAULT_PASSWORD_POLICY,
  confirmMismatch,
  newPasswordIssue,
  passwordLength,
  type NewPasswordIssue,
} from './password';
export { safeRedirect } from './redirect';
export {
  DEFAULT_REFRESH_INTERVAL_MS,
  defineSessionStore,
  type SessionStore,
  type SessionStoreOptions,
  type UseSessionStore,
} from './session';
export { installAuth, type InstallAuthOptions } from './setup';
export {
  PASSWORD_CHANGE_REQUIRED,
  createAuthStatusRelay,
  createSessionStatusHandlers,
  type AuthStatusHandlers,
  type AuthStatusRelay,
  type SessionStatusOptions,
} from './status';
export type {
  AuthSession,
  LoginInput,
  PasswordChangeInput,
  PasswordPolicy,
  ResettableSession,
  SessionApi,
  SessionMe,
  SessionUser,
} from './types';
