import { defineStore } from 'pinia';
import { computed, ref, shallowRef } from 'vue';
import { getMe, login as postLogin, logout as postLogout } from '@/api/accounts';
import { StoreApiError } from '@/api/http';
import type { LoginInput, Me } from '@/api/types';

const HTTP_UNAUTHORIZED = 401;

/** 401 说的是没有登录，在这里不算出错，返回 null；其余失败（断网、5xx）照常抛出 */
async function nullIfSignedOut<T>(request: Promise<T>): Promise<T | null> {
  try {
    return await request;
  } catch (error) {
    if (error instanceof StoreApiError && error.status === HTTP_UNAUTHORIZED) {
      return null;
    }
    throw error;
  }
}

/** 当前登录的人（GET /me）。只放内存，刷新页面重新取。 */
export const useSessionStore = defineStore('session', () => {
  const me = shallowRef<Me | null>(null);
  /** 问过一次 /me 了：me 为空就是没登录 */
  const loaded = ref(false);
  /** 用着的时候过期了，不是自己退出的：登录页要写明 */
  const expired = ref(false);
  /** 会话的编号，登录、退出、过期都换一个。编号对不上的 /me 是上一个会话的，晚到了也不用 */
  let current = 0;
  let pending: Promise<void> | undefined;

  const isStaff = computed(() => me.value?.kind === 'staff');
  /** 所属的发布者没有停用，能上传、撤回、申领 */
  const canPublish = computed(() => me.value?.publisher?.status === 'active');

  function set(next: Me | null): void {
    me.value = next;
    loaded.value = true;
  }

  /** 换了会话：登录了，或者没有了 */
  function start(next: Me | null): void {
    current += 1;
    pending = undefined;
    expired.value = false;
    set(next);
  }

  const reset = (): void => start(null);

  async function pull(): Promise<void> {
    const ticket = current;
    const next = await nullIfSignedOut(getMe());
    if (ticket === current) {
      set(next);
    }
  }

  /** 重新取 /me；同时来的几次调用共用一个请求。没登录不算错误，网络等错误照常抛出 */
  function refresh(): Promise<void> {
    const ticket = current;
    pending ??= pull().finally(() => {
      if (ticket === current) {
        pending = undefined;
      }
    });
    return pending;
  }

  /**
   * 有接口说没登录：用 /me 核实，可能是上一个会话的请求晚到了，现在的还有效。真的没了才清掉，
   * 返回 true；问不到的也当没了。几个接口同时来说，只有第一个返回 true。
   */
  async function expireIfLost(): Promise<boolean> {
    const ticket = current;
    const alive = await refresh().then(
      () => me.value !== null,
      () => false,
    );
    if (alive || ticket !== current) {
      return false;
    }
    reset();
    expired.value = true;
    return true;
  }

  async function login(input: LoginInput): Promise<void> {
    start(await postLogin(input));
  }

  /** 没退成的（断网、5xx）会话还在，照常抛出，仍是登录状态；会话早就没了的也算退出 */
  async function logout(): Promise<void> {
    await nullIfSignedOut(postLogout());
    reset();
  }

  return { me, loaded, expired, isStaff, canPublish, refresh, expireIfLost, login, logout, reset };
});

export type SessionStore = ReturnType<typeof useSessionStore>;
