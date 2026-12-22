import { computed, onScopeDispose, shallowReactive, watch } from 'vue';
import { getRun, listRunSteps } from '@/api/agentRuns';
import { useRunBridge } from '@/workflow/canvas/runBridge';
import type { Graph } from '@/workflow/dsl/types';
import {
  baseChain,
  buildCanvasView,
  MAX_BASE_CHAIN,
  type RunLookups,
  sameView,
  type ViewSource,
} from './canvasView';

/**
 * 按运行 id 拉一次、记下来（步骤、基准都不会再变）。拉失败的下次用到时再拉；所在组件卸载时中止。
 */
function useRunCache<T>(request: (runId: string, signal: AbortSignal) => Promise<T>) {
  const fetched = shallowReactive(new Map<string, T>());
  const requested = new Set<string>();
  const controller = new AbortController();

  function ensure(runId: string | null | undefined): void {
    if (!runId || requested.has(runId)) {
      return;
    }
    requested.add(runId);
    request(runId, controller.signal).then(
      (value) => fetched.set(runId, value),
      () => requested.delete(runId),
    );
  }

  onScopeDispose(() => controller.abort());
  return { get: (runId: string) => fetched.get(runId), ensure };
}

/**
 * 把调试面板正在看的运行写进桥（bridge.setView），画布据此画节点状态（admin-agent-v1.md 第 5.3、5.6、5.8 节）。
 * 历史运行另拉它的步骤；from_node 沿基准链拉每一层的步骤（GET /runs/{id}/steps）和基准（GET /runs/{id}）。
 * source 为 null（还没跑过、新会话）时画布清掉运行状态；卸载时也清掉。没有桥（只读查看）时什么也不做。
 */
export function useCanvasView(
  source: () => ViewSource | null,
  graph: () => Graph | null | undefined,
): void {
  const bridge = useRunBridge();
  if (!bridge) {
    return;
  }
  const steps = useRunCache(listRunSteps);
  const bases = useRunCache((runId, signal) =>
    getRun(runId, signal).then((run) => run.base_run_id),
  );
  const lookups: RunLookups = { steps: steps.get, baseOf: bases.get };

  // 链上除最后一层外的基准都已拉到（链就是按它们接起来的），只差最后一层的
  const wanted = computed(() => {
    const current = source();
    const chain =
      current?.mode === 'from_node' && current.baseRunId
        ? baseChain(current.baseRunId, bases.get)
        : [];
    return { own: current?.fromSteps ? current.runId : null, chain };
  });
  watch(
    wanted,
    ({ own, chain }) => {
      steps.ensure(own);
      chain.forEach((runId) => steps.ensure(runId));
      if (chain.length < MAX_BASE_CHAIN) {
        bases.ensure(chain.at(-1));
      }
    },
    { immediate: true },
  );

  const view = computed(() => {
    const current = source();
    return current ? buildCanvasView(current, lookups, graph()) : null;
  });
  // 内容没变（如回答逐字到达）时不换，画布不用重画
  watch(
    view,
    (next) => {
      if (!sameView(bridge.view.value, next)) {
        bridge.setView(next);
      }
    },
    { immediate: true },
  );
  onScopeDispose(() => bridge.setView(null));
}
