import { getCurrentScope, onScopeDispose } from 'vue';

/** 输入框停止输入多久后才提交（筛选、搜索）；回车、清空立即提交 */
export const INPUT_DEBOUNCE_MS = 300;

export interface Debounced<T> {
  /** 停顿 delayMs 后提交；期间再次调用会重新计时 */
  schedule(value: T): void;
  /** 立即提交（回车、清空），并取消还没到点的那次 */
  flush(value: T): void;
  cancel(): void;
}

/**
 * 输入停顿后再提交（如关键词筛选）；所在组件卸载时自动取消。
 * 提交函数不需要参数时 T 为 void，schedule()、flush() 不用传值。
 * @example
 * const search = useDebounced((q: string) => (filters.q = q));
 * <ElInput @input="search.schedule" @clear="search.flush('')" />
 */
export function useDebounced<T = void>(
  commit: (value: T) => void,
  delayMs = INPUT_DEBOUNCE_MS,
): Debounced<T> {
  let timer: ReturnType<typeof setTimeout> | undefined;

  function cancel(): void {
    if (timer !== undefined) {
      clearTimeout(timer);
      timer = undefined;
    }
  }

  function flush(value: T): void {
    cancel();
    commit(value);
  }

  function schedule(value: T): void {
    cancel();
    timer = setTimeout(() => flush(value), delayMs);
  }

  if (getCurrentScope()) {
    onScopeDispose(cancel);
  }
  return { schedule, flush, cancel };
}
