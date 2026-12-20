import { ProblemDetailError } from '@agent-platform/api-client';
import { shallowReactive, watch } from 'vue';
import { fetchGrants, type GrantListOut, type ResourceKey } from '@/api/grants';
import { showProblem } from '@/api/problem';
import { useLatestLoad } from '@/composables/useLatestLoad';

const HTTP_FORBIDDEN = 403;
const HTTP_NOT_FOUND = 404;

/** loading 首次加载；ready 有数据；denied 无权（或已失去权限）；failed 其他加载失败 */
export type GrantPanelStatus = 'loading' | 'ready' | 'denied' | 'failed';

export interface ResourceGrants {
  readonly data: GrantListOut | null;
  readonly status: GrantPanelStatus;
  /** 正在请求列表（首次或改动后重新拉取） */
  readonly loading: boolean;
  reload(): Promise<void>;
  /**
   * 执行一次改动，成功失败都重新拉列表（my_actions、可授级别可能变了）。
   * 失败时提示错误；返回是否成功。
   */
  mutate(task: (resource: ResourceKey) => Promise<unknown>): Promise<boolean>;
}

/** 403 / 404：对这个资源没有 grant 动作，或者刚把自己的权限改没了 */
export function isAccessLost(error: unknown): boolean {
  if (!(error instanceof ProblemDetailError)) {
    return false;
  }
  return error.problem.status === HTTP_FORBIDDEN || error.problem.status === HTTP_NOT_FOUND;
}

function keyOf(resource: ResourceKey): string {
  return `${resource.resourceType}/${resource.resourceId}`;
}

/**
 * 资源授权面板的数据：资源变化时重新加载，并发请求只认最后一次。
 * 拉取遇到 403 / 404 只把状态置为 denied，不弹错误，也不自动重试。
 */
export function useResourceGrants(source: () => ResourceKey): ResourceGrants {
  const state = shallowReactive({
    data: null as GrantListOut | null,
    status: 'loading' as GrantPanelStatus,
  });
  const load = useLatestLoad({
    onError: (error) => {
      state.status = isAccessLost(error) ? 'denied' : 'failed';
    },
  });

  function reload(): Promise<void> {
    return load.run(
      (signal) => fetchGrants(source(), signal),
      (data) => {
        state.data = data;
        state.status = 'ready';
      },
    );
  }

  async function mutate(task: (resource: ResourceKey) => Promise<unknown>): Promise<boolean> {
    try {
      await task(source());
      return true;
    } catch (error) {
      showProblem(error);
      return false;
    } finally {
      await reload();
    }
  }

  watch(
    () => keyOf(source()),
    () => {
      state.data = null;
      state.status = 'loading';
      void reload();
    },
    { immediate: true },
  );

  return {
    get data() {
      return state.data;
    },
    get status() {
      return state.status;
    },
    get loading() {
      return load.loading;
    },
    reload,
    mutate,
  };
}
