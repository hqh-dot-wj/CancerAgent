import type { AuthSession } from './types';

/** 切回窗口时刷新 /me 的最短间隔：频繁切换标签页不会反复请求 */
export const FOCUS_REFRESH_INTERVAL_MS = 30_000;

export interface FocusRefreshOptions {
  /** 最短间隔（毫秒），默认 FOCUS_REFRESH_INTERVAL_MS */
  intervalMs?: number;
  /** 监听的窗口，默认全局 window（测试时可替换） */
  target?: Window;
}

/**
 * 窗口重新获得焦点、标签页切回可见时节流刷新 /me，
 * 让管理员在别处调整的权限尽快反映到菜单和按钮上。返回取消监听的函数。
 */
export function installFocusRefresh(
  session: () => AuthSession,
  options: FocusRefreshOptions = {},
): () => void {
  const { intervalMs = FOCUS_REFRESH_INTERVAL_MS, target = window } = options;
  const doc = target.document;

  const onActive = (): void => {
    const store = session();
    if (store.isAuthenticated && doc.visibilityState !== 'hidden') {
      void store.refresh(intervalMs);
    }
  };

  target.addEventListener('focus', onActive);
  doc.addEventListener('visibilitychange', onActive);
  return () => {
    target.removeEventListener('focus', onActive);
    doc.removeEventListener('visibilitychange', onActive);
  };
}
