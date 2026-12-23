import { type MaybeRefOrGetter, onScopeDispose, toValue, watch } from 'vue';

/** 状态会自己变的页面（检查中、签名中、等着生效的变动、验证中）隔这么久查一次 */
export const POLL_INTERVAL_MS = 4_000;

/**
 * active 为真时每隔一段时间调一次 fn，为假、离开页面、标签页不可见时停；标签页重新可见时马上补一次。
 * 上一次还没回来就跳过这一次。fn 失败不打断轮询，下个周期再试。
 */
export function usePolling(
  fn: () => Promise<unknown>,
  active: MaybeRefOrGetter<boolean>,
  intervalMs = POLL_INTERVAL_MS,
): void {
  let timer: ReturnType<typeof setInterval> | undefined;
  let running = false;

  const isWanted = (): boolean => toValue(active) && document.visibilityState !== 'hidden';

  async function tick(): Promise<void> {
    if (running) {
      return;
    }
    running = true;
    try {
      await fn();
    } catch {
      // 页面自己的加载状态会显示错误，轮询只管下次再试
    } finally {
      running = false;
    }
  }

  function stop(): void {
    clearInterval(timer);
    timer = undefined;
  }

  function sync(): void {
    if (!isWanted()) {
      stop();
    } else if (timer === undefined) {
      timer = setInterval(() => void tick(), intervalMs);
    }
  }

  function onVisibility(): void {
    sync();
    if (isWanted()) {
      void tick();
    }
  }

  watch(() => toValue(active), sync, { immediate: true });
  document.addEventListener('visibilitychange', onVisibility);
  onScopeDispose(() => {
    stop();
    document.removeEventListener('visibilitychange', onVisibility);
  });
}
