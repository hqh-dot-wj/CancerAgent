import { getCurrentScope, onScopeDispose, shallowReactive } from 'vue';

/** 一次加载：signal 在下一次加载开始、或所在组件卸载时中止 */
export type LoadTask<T> = (signal: AbortSignal) => Promise<T>;

export interface LatestLoadOptions {
  /** 最后一次加载失败时调用（如已有数据时弹提示）；被后来的加载取代的请求失败不会走到这里 */
  onError?(error: unknown): void;
}

/**
 * 整块数据（不分页的列表、详情）的加载状态（不要解构，直接用 load.loading）。
 * 连续发起多次加载时只采纳最后一次：先发的请求后回来，成功、失败都丢掉，也不改 loading。
 */
export interface LatestLoad {
  /** 最后一次加载还没结束 */
  readonly loading: boolean;
  /** 最后一次加载失败；重新加载时清掉 */
  readonly failed: boolean;
  /** 最后一次加载的错误（failed 时有值） */
  readonly error: unknown;
  /** 发起一次加载；它仍是最后一次时把结果交给 apply */
  run<T>(task: LoadTask<T>, apply: (result: T) => void): Promise<void>;
}

/**
 * @example
 * const load = useLatestLoad({ onError: showProblem });
 * const reload = () => load.run(listGroups, (next) => (groups.value = next));
 * <div v-loading="load.loading">…</div>
 */
export function useLatestLoad(options: LatestLoadOptions = {}): LatestLoad {
  const state = shallowReactive({ loading: false, failed: false, error: undefined as unknown });
  let seq = 0;
  let controller: AbortController | undefined;

  async function run<T>(task: LoadTask<T>, apply: (result: T) => void): Promise<void> {
    controller?.abort();
    const current = new AbortController();
    controller = current;
    seq += 1;
    const ticket = seq;
    state.loading = true;
    state.failed = false;
    state.error = undefined;
    try {
      const result = await task(current.signal);
      if (ticket === seq) {
        apply(result);
      }
    } catch (error) {
      if (ticket === seq) {
        state.failed = true;
        state.error = error;
        options.onError?.(error);
      }
    } finally {
      if (ticket === seq) {
        state.loading = false;
      }
    }
  }

  if (getCurrentScope()) {
    // 卸载后回来的结果一律丢掉
    onScopeDispose(() => {
      seq += 1;
      controller?.abort();
    });
  }
  return Object.assign(state, { run });
}
