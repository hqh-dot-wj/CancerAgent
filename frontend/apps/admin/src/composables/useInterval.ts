import { getCurrentScope, type MaybeRefOrGetter, onScopeDispose, toValue, watch } from 'vue';

export interface IntervalOptions {
  /** 为真时才轮询（如列表里还有处理中的行、页签正显示）；默认一直轮询 */
  active?: MaybeRefOrGetter<boolean>;
}

export interface IntervalHandle {
  /** 停止轮询；所在组件卸载时会自动停止 */
  stop(): void;
}

/**
 * 轮询：active 为真且页面可见时每 ms 毫秒调一次 fn。
 * - 上一次还没完成时跳过这一次，不叠加请求；
 * - 页面隐藏（切到别的标签页）时暂停，重新可见时立即补一次；
 * - active 从假变真时不立即调用，等下一个周期（刚加载完的数据不用马上再拉）。
 * @example useInterval(() => list.reload(), POLL_MS, { active: hasProcessing });
 */
export function useInterval(
  fn: () => Promise<unknown> | unknown,
  ms: number,
  options: IntervalOptions = {},
): IntervalHandle {
  let timer: ReturnType<typeof setInterval> | undefined;
  let running = false;
  let stopped = false;

  const isActive = (): boolean => toValue(options.active ?? true) && !stopped;
  const isVisible = (): boolean => document.visibilityState !== 'hidden';

  async function tick(): Promise<void> {
    if (running || !isActive() || !isVisible()) {
      return;
    }
    running = true;
    try {
      await fn();
    } catch {
      // 轮询失败不打断：调用方的加载状态里已有错误，下一个周期再试
    } finally {
      running = false;
    }
  }

  function clear(): void {
    if (timer !== undefined) {
      clearInterval(timer);
      timer = undefined;
    }
  }

  function sync(): void {
    if (isActive() && timer === undefined) {
      timer = setInterval(() => void tick(), ms);
    } else if (!isActive()) {
      clear();
    }
  }

  function onVisibility(): void {
    if (isVisible()) {
      void tick();
    }
  }

  const stopWatch = watch(() => toValue(options.active ?? true), sync, { immediate: true });
  document.addEventListener('visibilitychange', onVisibility);

  function stop(): void {
    stopped = true;
    clear();
    stopWatch();
    document.removeEventListener('visibilitychange', onVisibility);
  }

  if (getCurrentScope()) {
    onScopeDispose(stop);
  }
  return { stop };
}
