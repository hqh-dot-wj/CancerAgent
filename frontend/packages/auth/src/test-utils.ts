import { vi } from 'vitest';
import type { SessionApi, SessionMe } from './types';

const POLICY_MIN_LENGTH = 15;
const POLICY_MAX_LENGTH = 128;

/** 测试用的 MeOut */
export function makeMe(overrides: Partial<SessionMe> = {}): SessionMe {
  return {
    user: { id: 'u1', username: 'alice', display_name: 'Alice', email: null },
    permissions: ['iam.user.read'],
    is_super_admin: false,
    must_change_password: false,
    password_policy: { min_length: POLICY_MIN_LENGTH, max_length: POLICY_MAX_LENGTH },
    ...overrides,
  };
}

/** 可控的 SessionApi 替身：me() 返回 state.current（null 表示未登录） */
export function fakeApi(initial: SessionMe | null = null) {
  const state = { current: initial };
  const api = {
    me: vi.fn<SessionApi['me']>(async () => state.current),
    login: vi.fn<SessionApi['login']>(async () => {
      state.current = state.current ?? makeMe();
      return state.current;
    }),
    logout: vi.fn<SessionApi['logout']>(async () => {
      state.current = null;
    }),
    changePassword: vi.fn<SessionApi['changePassword']>(async () => {
      if (state.current) {
        state.current = { ...state.current, must_change_password: false };
      }
    }),
  };
  return { api, state };
}

/** 手动控制结果的 Promise */
export function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}
