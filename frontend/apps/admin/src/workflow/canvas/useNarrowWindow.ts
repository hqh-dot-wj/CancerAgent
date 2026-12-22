import { onScopeDispose, type Ref, ref } from 'vue';

/**
 * 窗口比 SIDE_BY_SIDE_MIN_WIDTH 窄（admin-agent-v1.md 第 1.3 节）：节点配置面板和调试面板只开一个，
 * 打开一个就收起另一个。环境里没有 matchMedia（jsdom）时按不窄算。
 */

export const SIDE_BY_SIDE_MIN_WIDTH = 1440;

export function useNarrowWindow(): Readonly<Ref<boolean>> {
  const query =
    typeof window.matchMedia === 'function'
      ? window.matchMedia(`(max-width: ${SIDE_BY_SIDE_MIN_WIDTH - 1}px)`)
      : null;
  const narrow = ref(query?.matches ?? false);

  function update(event: MediaQueryListEvent): void {
    narrow.value = event.matches;
  }

  query?.addEventListener('change', update);
  onScopeDispose(() => query?.removeEventListener('change', update));
  return narrow;
}
