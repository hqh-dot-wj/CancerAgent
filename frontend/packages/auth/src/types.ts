/**
 * 会话相关的类型：结构取自后端 /api/auth/v1 的生成类型（MeOut、LoginIn、PasswordChangeIn），
 * 这里只起别名，不手写字段。接口函数由应用注入（见 SessionApi，常用 createSessionApi 生成）。
 */

import type { components } from '@agent-platform/api-client';

type Schemas = components['schemas'];

export type SessionUser = Schemas['MeUserOut'];

export type PasswordPolicy = Schemas['PasswordPolicyOut'];

/** 后端 MeOut：登录接口与 GET /me 的返回；permissions 是有效权限码（超级管理员为全部） */
export type SessionMe = Schemas['MeOut'];

export type LoginInput = Schemas['LoginIn'];

export type PasswordChangeInput = Schemas['PasswordChangeIn'];

/**
 * 应用注入的接口函数。
 * me() 在未登录（401）时返回 null；网络错误等其他失败照常抛出。
 */
export interface SessionApi {
  me(): Promise<SessionMe | null>;
  login(input: LoginInput): Promise<SessionMe>;
  logout(): Promise<void>;
  changePassword(input: PasswordChangeInput): Promise<void>;
}

/** 守卫、<Can>、焦点刷新用到的会话能力（useSessionStore() 的实例满足它） */
export interface AuthSession {
  readonly me: SessionMe | null;
  readonly loaded: boolean;
  readonly isAuthenticated: boolean;
  readonly mustChangePassword: boolean;
  has(code: string): boolean;
  fetchMe(): Promise<SessionMe | null>;
  refresh(minIntervalMs?: number): Promise<void>;
}

/** 处理 401 / 403 时还要能清空本地状态（useSessionStore() 的实例满足它） */
export interface ResettableSession extends AuthSession {
  reset(): void;
}
