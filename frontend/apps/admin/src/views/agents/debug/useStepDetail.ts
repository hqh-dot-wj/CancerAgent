import type { ToolCallState } from '@agent-platform/chat-ui';
import { computed, ref, shallowRef, watch } from 'vue';
import { getRunStep, type RunStepDetailOut, type RunStepOut } from '@/api/agentRuns';
import { showProblem } from '@/api/problem';
import { type LatestLoad, useLatestLoad } from '@/composables/useLatestLoad';
import { ERROR_POLICY_TYPES } from '@/workflow/dsl/nodeIo';
import type { NodeType } from '@/workflow/dsl/types';

/** 步骤的完整输入输出和 detail（admin-agent-v1.md 第 5.5、17 节）什么时候取、取哪一份，StepDetail 用 */

export interface StepDetailProps {
  readonly runId: string;
  readonly step: RunStepOut;
  /** 还在跑的节点：事件流归并出的工具调用 */
  readonly liveToolCalls: readonly ToolCallState[] | null;
}

// detail 里有工具调用、请求、子运行、代码输出，或者输出里有产出文件的节点
const DETAIL_TYPES: ReadonlySet<string> = new Set([
  'agent',
  'skill',
  'tool',
  'http_request',
  'subflow',
  'code',
]);

/** 不点「完整内容」也要取：上面几种节点，或者失败了、可能按错误策略处理过 */
function wantsDetail(step: RunStepOut): boolean {
  const type = step.node_type;
  return (
    DETAIL_TYPES.has(type) || (step.status === 'failed' && ERROR_POLICY_TYPES.has(type as NodeType))
  );
}

export function useStepDetail(props: StepDetailProps) {
  const detail = shallowRef<RunStepDetailOut | null>(null);
  // 点过「完整内容」：输入、输出换成 detail 里的完整值
  const expanded = ref(false);
  const load = useLatestLoad({ onError: showProblem });
  const quiet = useLatestLoad();

  function fetchDetail(loader: LatestLoad): void {
    void loader.run(
      (signal) => getRunStep(props.runId, props.step.id, signal),
      (result) => {
        detail.value = result;
      },
    );
  }

  // 换了步骤、步骤的状态变了（跑完了）时重取；点过「完整内容」的接着显示完整值
  watch(
    () => [props.runId, props.step.id, props.step.status, props.liveToolCalls === null] as const,
    () => {
      detail.value = null;
      if (expanded.value) {
        fetchDetail(load);
      } else if (props.liveToolCalls === null && wantsDetail(props.step)) {
        fetchDetail(quiet);
      }
    },
    { immediate: true },
  );

  function showFull(): void {
    expanded.value = true;
    if (!detail.value) {
      fetchDetail(load);
    }
  }

  return {
    detail,
    /** 点过「完整内容」以后的完整值；没点过、还没取到时为 null */
    full: computed(() => (expanded.value ? detail.value : null)),
    load,
    showFull,
  };
}
