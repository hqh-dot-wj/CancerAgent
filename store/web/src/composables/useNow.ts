import { onScopeDispose, readonly, ref } from 'vue';

const TICK_MS = 5_000;

/** 会往前走的当前时间（毫秒），用来判断认领这类到点就失效的状态 */
export function useNow() {
  const now = ref(Date.now());
  const timer = setInterval(() => (now.value = Date.now()), TICK_MS);
  onScopeDispose(() => clearInterval(timer));
  return readonly(now);
}
