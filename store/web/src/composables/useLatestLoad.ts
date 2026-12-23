import { getCurrentScope, onScopeDispose, shallowReactive } from 'vue';

export interface LatestLoad {
  /** 最后一次加载还没结束；静默的不算 */
  readonly loading: boolean;
  /** 最后一次加载的错误；重新加载时清掉。静默加载失败不记 */
  readonly error: unknown;
  /**
   * 发起一次加载；它仍是最后一次时把结果交给 apply。
   * quiet 用于轮询：不显示加载状态，失败时保留现有的数据；正在加载时跳过。
   */
  run<T>(task: () => Promise<T>, apply: (result: T) => void, quiet?: boolean): Promise<void>;
}

/**
 * 整块数据（详情、不分页的列表）的加载状态，不要解构。连续发起几次时只认最后一次：
 * 先发的请求后回来，成功、失败都丢掉。组件卸载以后回来的也丢掉。
 */
export function useLatestLoad(): LatestLoad {
  const state = shallowReactive({ loading: false, error: undefined as unknown });
  let latest = 0;

  async function run<T>(
    task: () => Promise<T>,
    apply: (result: T) => void,
    quiet = false,
  ): Promise<void> {
    if (quiet && state.loading) {
      return;
    }
    latest += 1;
    const ticket = latest;
    if (!quiet) {
      state.loading = true;
      state.error = undefined;
    }
    try {
      const result = await task();
      if (ticket === latest) {
        state.error = undefined;
        apply(result);
      }
    } catch (error) {
      if (ticket === latest && !quiet) {
        state.error = error;
      }
    } finally {
      if (ticket === latest) {
        state.loading = false;
      }
    }
  }

  if (getCurrentScope()) {
    onScopeDispose(() => {
      latest += 1;
    });
  }
  return Object.assign(state, { run });
}
