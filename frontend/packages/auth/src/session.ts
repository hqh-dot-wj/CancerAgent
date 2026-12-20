import { defineStore } from 'pinia';
import { computed, ref, shallowRef } from 'vue';
import type { LoginInput, PasswordChangeInput, SessionApi, SessionMe } from './types';

/** refresh() 默认的最短间隔：短时间内多个 403 只触发一次 /me */
export const DEFAULT_REFRESH_INTERVAL_MS = 5_000;

export interface SessionStoreOptions {
  /** Pinia store id，默认 session */
  id?: string;
  /** refresh() 不带参数时的最短间隔（毫秒） */
  refreshIntervalMs?: number;
}

interface ResolvedOptions {
  id: string;
  refreshIntervalMs: number;
}

/**
 * /me 的拉取与节流。epoch 在登录、退出、改密时递增：
 * 之前发出、之后才返回的 /me 结果作废，避免把旧会话写回来。
 */
function createSessionCore(api: SessionApi, settings: ResolvedOptions) {
  const me = shallowRef<SessionMe | null>(null);
  const loaded = ref(false);
  let pending: Promise<SessionMe | null> | null = null;
  let fetchedAt = Number.NEGATIVE_INFINITY;
  let epoch = 0;

  function apply(next: SessionMe | null): SessionMe | null {
    me.value = next;
    loaded.value = true;
    fetchedAt = Date.now();
    return next;
  }

  function invalidate(): void {
    epoch += 1;
    pending = null;
  }

  /** 拉取 /me；并发调用共用一个请求。网络等错误照常抛出，已有状态保持不变 */
  function fetchMe(): Promise<SessionMe | null> {
    if (pending) {
      return pending;
    }
    const started = epoch;
    const request: Promise<SessionMe | null> = api
      .me()
      .then((next) => (started === epoch ? apply(next) : me.value))
      .finally(() => {
        if (pending === request) {
          pending = null;
        }
      });
    pending = request;
    return request;
  }

  /** 节流刷新：距上次拉取不足 minIntervalMs 时跳过；失败不打扰用户，下次再试 */
  async function refresh(minIntervalMs = settings.refreshIntervalMs): Promise<void> {
    if (!pending && Date.now() - fetchedAt < minIntervalMs) {
      return;
    }
    try {
      await fetchMe();
    } catch {
      // 后台刷新失败时保持现状
    }
  }

  return { me, loaded, apply, invalidate, fetchMe, refresh };
}

/**
 * 定义会话 store（权限只放内存，不写 localStorage / sessionStorage）。
 * 返回 Pinia 的 useSessionStore；接口函数由应用注入。
 */
export function defineSessionStore(api: SessionApi, options: SessionStoreOptions = {}) {
  const settings: ResolvedOptions = {
    id: options.id ?? 'session',
    refreshIntervalMs: options.refreshIntervalMs ?? DEFAULT_REFRESH_INTERVAL_MS,
  };

  return defineStore(settings.id, () => {
    const core = createSessionCore(api, settings);
    const { me, loaded } = core;

    const isAuthenticated = computed(() => me.value !== null);
    const permissions = computed<ReadonlySet<string>>(() => new Set(me.value?.permissions ?? []));
    const isSuperAdmin = computed(() => me.value?.is_super_admin === true);
    const mustChangePassword = computed(() => me.value?.must_change_password === true);

    /** 是否持有功能权限码；超级管理员恒为真 */
    function has(code: string): boolean {
      return isSuperAdmin.value || permissions.value.has(code);
    }

    async function login(input: LoginInput): Promise<SessionMe> {
      const result = await api.login(input);
      core.invalidate();
      core.apply(result);
      return result;
    }

    /** 退出：接口失败（网络等）也清掉本地状态 */
    async function logout(): Promise<void> {
      try {
        await api.logout();
      } catch {
        // 会话 Cookie 由后端清除；这里只保证本地回到未登录
      }
      reset();
    }

    /** 改密成功后后端会换发会话 Cookie；先在本地解除待改密，再按服务端结果刷新 */
    async function changePassword(input: PasswordChangeInput): Promise<void> {
      await api.changePassword(input);
      core.invalidate();
      if (me.value) {
        me.value = { ...me.value, must_change_password: false };
      }
      await core.refresh(0);
    }

    /** 清空登录状态，视为已确认未登录 */
    function reset(): void {
      core.invalidate();
      me.value = null;
      loaded.value = true;
    }

    return {
      me,
      loaded,
      isAuthenticated,
      permissions,
      isSuperAdmin,
      mustChangePassword,
      has,
      fetchMe: core.fetchMe,
      refresh: core.refresh,
      login,
      logout,
      changePassword,
      reset,
    };
  });
}

export type UseSessionStore = ReturnType<typeof defineSessionStore>;
export type SessionStore = ReturnType<UseSessionStore>;
