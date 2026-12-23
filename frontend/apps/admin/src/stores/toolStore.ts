import { problemCode } from '@agent-platform/api-client';
import { defineStore } from 'pinia';
import { computed, ref, shallowRef } from 'vue';
import { getStoreStatus, requestStoreSync, type StoreStatusOut } from '@/api/store';

type Availability = 'unknown' | 'enabled' | 'disabled';

/**
 * 有没有启用仓库、目录的同步状态（store-v1.md 7.7、12.1）。没有启用时 /store/status 是
 * 404 STORE_NOT_ENABLED，仓库的菜单、按钮都不显示；还没问过、问的时候出错也按没启用处理。
 * - 一次会话问一次就够，用 ensure；仓库页要看同步进度，用 refresh；
 * - 调用前先判断权限：看状态要 tool.read，立即同步要 tool.install。
 */
export const useToolStore = defineStore('admin-tool-store', () => {
  const availability = ref<Availability>('unknown');
  const status = shallowRef<StoreStatusOut | null>(null);
  /** 最近一次取状态失败的错误；没有启用仓库不算 */
  const error = shallowRef<unknown>();
  let asking: Promise<void> | undefined;
  // 取状态、立即同步可能交错返回，只认最后发起的一次
  let seq = 0;

  const enabled = computed(() => availability.value === 'enabled');
  const disabled = computed(() => availability.value === 'disabled');

  function accept(next: StoreStatusOut): void {
    availability.value = 'enabled';
    status.value = next;
    error.value = undefined;
  }

  function reject(cause: unknown): void {
    if (problemCode(cause) === 'STORE_NOT_ENABLED') {
      availability.value = 'disabled';
      status.value = null;
      error.value = undefined;
    } else {
      error.value = cause;
    }
  }

  /** 重新取一次状态；失败记在 error 里，不抛 */
  async function refresh(): Promise<void> {
    seq += 1;
    const ticket = seq;
    try {
      const next = await getStoreStatus();
      if (ticket === seq) {
        accept(next);
      }
    } catch (cause) {
      if (ticket === seq) {
        reject(cause);
      }
    }
  }

  /** 问一次有没有启用仓库；同时来问的共用一次请求，上次出错的会再问 */
  function ensure(): Promise<void> {
    if (availability.value !== 'unknown') {
      return Promise.resolve();
    }
    asking ??= refresh().finally(() => {
      asking = undefined;
    });
    return asking;
  }

  /** 立即同步；失败照常抛给页面提示 */
  async function sync(): Promise<void> {
    seq += 1;
    const ticket = seq;
    const next = await requestStoreSync();
    if (ticket === seq) {
      accept(next);
    }
  }

  return { enabled, disabled, status, error, ensure, refresh, sync };
});
