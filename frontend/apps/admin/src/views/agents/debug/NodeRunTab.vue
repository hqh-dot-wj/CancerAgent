<script setup lang="ts">
import type { ToolCallState } from '@agent-platform/chat-ui';
import { vLoading } from 'element-plus';
import { computed, ref, shallowRef, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { listRunSteps, type RunStepOut } from '@/api/agentRuns';
import { showProblem } from '@/api/problem';
import EmptyState from '@/components/common/EmptyState.vue';
import { useInterval } from '@/composables/useInterval';
import { useLatestLoad } from '@/composables/useLatestLoad';
import { useRunBridge } from '@/workflow/canvas/runBridge';
import RunReadouts from './RunReadouts.vue';
import RunStatusTag from './RunStatusTag.vue';
import { clockTime } from './runFormat';
import StepDetail from './StepDetail.vue';

/**
 * 配置面板的「运行」页签（admin-agent-v1.md 第 5.5 节）：这个节点在画布当前显示的运行里的步骤，
 * 内容同运行详情的步骤行（状态、耗时、token、轮次、次数、开始时间，下面是 StepDetail 的输入、输出、错误）。
 * 运行取 useRunBridge().view；节点是 reused 时步骤在它的 sourceRunId 那次运行里（连着从这里往下跑时
 * 可能是更早的基准），没有时取 baseRunId，另标「沿用」。面板窄，步骤逐个竖着列，不用表格。
 * 画布的 run 插槽里放它。
 */
defineOptions({ name: 'NodeRunTab' });

const props = defineProps<{ nodeId: string }>();

// 步骤每 0.5 秒批量写一次（agent-v1.md 14.5）：节点刚结束时接口里可能还是旧的，隔一会儿再拉，最多几次
const SYNC_MS = 1000;
const SYNC_TRIES = 5;
const LIVE_STATUSES: ReadonlySet<string> = new Set(['running', 'paused']);

const { t } = useI18n();
const bridge = useRunBridge();
const loaded = shallowRef<{ runId: string; steps: readonly RunStepOut[] } | null>(null);
const load = useLatestLoad({ onError: showProblem });
const tries = ref(0);

const entry = computed(() => bridge?.view.value?.nodes.get(props.nodeId) ?? null);
const reused = computed(() => entry.value?.status === 'reused');
const runId = computed(() => {
  const view = bridge?.view.value;
  if (!view || !entry.value) {
    return null;
  }
  return reused.value ? (entry.value.sourceRunId ?? view.baseRunId) : view.runId;
});
const steps = computed(() =>
  loaded.value && loaded.value.runId === runId.value
    ? loaded.value.steps.filter((step) => step.node_id === props.nodeId)
    : [],
);

/**
 * 节点还在跑或停着：最后一步的工具调用用事件流归并出的（步骤详情在节点结束或暂停时才写进去）
 */
function liveCallsOf(step: RunStepOut): readonly ToolCallState[] | null {
  const current = entry.value;
  if (!current?.toolCalls || !LIVE_STATUSES.has(current.status) || step !== steps.value.at(-1)) {
    return null;
  }
  return current.toolCalls;
}

/** 接口里这个节点的最后一步和画布上的状态对得上；还在跑、沿用的不用对 */
const synced = computed(() => {
  const status = entry.value?.status;
  if (!status || status === 'running' || status === 'reused') {
    return true;
  }
  return steps.value.at(-1)?.status === status;
});

function refresh(): Promise<void> {
  const id = runId.value;
  if (!id) {
    loaded.value = null;
    return Promise.resolve();
  }
  return load.run(
    (signal) => listRunSteps(id, signal),
    (list) => {
      loaded.value = { runId: id, steps: list };
    },
  );
}

// 换了运行、这个节点的状态变了（流式中跑完了）时重拉
watch(
  () => [runId.value, entry.value?.status, entry.value?.elapsedMs] as const,
  () => {
    tries.value = 0;
    void refresh();
  },
  { immediate: true },
);

useInterval(
  () => {
    tries.value += 1;
    return refresh();
  },
  SYNC_MS,
  { active: () => !synced.value && !load.loading && tries.value < SYNC_TRIES },
);

function tokensOf(step: RunStepOut) {
  const { input, output } = step.tokens;
  return input === 0 && output === 0 ? null : { input_tokens: input, output_tokens: output };
}
</script>

<template>
  <div v-loading="load.loading" class="node-run-tab">
    <div v-for="step in steps" :key="step.id" class="node-run-tab__step">
      <div class="node-run-tab__head">
        <RunStatusTag :status="step.status" />
        <RunStatusTag v-if="reused" status="reused" />
        <span v-if="typeof step.iteration_index === 'number'" class="node-run-tab__extra">
          {{ t('agentRuns.steps.iteration', { n: step.iteration_index + 1 }) }}
        </span>
        <span v-if="step.attempt > 1" class="node-run-tab__extra">
          {{ t('agentRuns.steps.attempt', { n: step.attempt }) }}
        </span>
        <RunReadouts :elapsed-ms="step.elapsed_ms" :usage="tokensOf(step)" />
        <span class="node-run-tab__time">{{ clockTime(step.started_at) }}</span>
      </div>
      <StepDetail v-if="runId" :run-id="runId" :step="step" :live-tool-calls="liveCallsOf(step)" />
    </div>
    <EmptyState v-if="steps.length === 0 && !load.loading" :text="t('agentRuns.steps.empty')" />
  </div>
</template>

<style scoped lang="scss">
.node-run-tab {
  display: flex;
  flex-direction: column;
  gap: 16px;
  min-height: 80px;

  &__step {
    display: grid;
    gap: 8px;
  }

  &__head {
    display: flex;
    flex-wrap: wrap;
    gap: 6px 10px;
    align-items: center;
  }

  &__extra {
    font-size: 12px;
    color: var(--ap-text-secondary);
  }

  &__time {
    margin-left: auto;
    font-size: 12px;
    font-variant-numeric: tabular-nums;
    color: var(--ap-text-secondary);
  }
}
</style>
