<script setup lang="ts">
import { formatDateTime } from '@agent-platform/shared';
import { ElDrawer, vLoading } from 'element-plus';
import { computed, shallowRef, watch } from 'vue';
import { getRun, listRunSteps, type RunOut, type RunStepOut } from '@/api/agentRuns';
import { showProblem } from '@/api/problem';
import { useLatestLoad } from '@/composables/useLatestLoad';
import type { Graph } from '@/workflow/dsl/types';
import RunReadouts from './RunReadouts.vue';
import RunStatusTag from './RunStatusTag.vue';
import RunStepsTable from './RunStepsTable.vue';
import { isTerminalStatus } from './runFormat';
import { useRunText } from './runText';

/**
 * 运行详情（admin-agent-v1.md 第 5.5 节）：顶部是开始时间、状态、读数（耗时、token、花费），
 * 失败时的错误文案；下面是步骤表。打开、换运行时拉一次运行和步骤。
 */
const props = defineProps<{
  runId: string;
  /** 当前草稿：步骤的节点名取它的 title */
  graph: Graph | null;
}>();

const visible = defineModel<boolean>({ required: true });

const text = useRunText();
const detail = shallowRef<{ run: RunOut; steps: RunStepOut[] } | null>(null);
const load = useLatestLoad({ onError: showProblem });

const shown = computed(() => (detail.value?.run.id === props.runId ? detail.value : null));
const errorText = computed(() => text.errorText(shown.value?.run.error));

async function fetchDetail(signal: AbortSignal) {
  const id = props.runId;
  const [run, steps] = await Promise.all([getRun(id, signal), listRunSteps(id, signal)]);
  return { run, steps };
}

watch(
  () => [visible.value, props.runId] as const,
  ([open]) => {
    if (open) {
      void load.run(fetchDetail, (result) => {
        detail.value = result;
      });
    }
  },
  { immediate: true },
);
</script>

<template>
  <ElDrawer v-model="visible" size="760px" append-to-body destroy-on-close>
    <template #header="{ titleId }">
      <div class="run-detail__head">
        <h2 :id="titleId" class="run-detail__title">
          {{ formatDateTime(shown?.run.started_at ?? shown?.run.created_at) }}
        </h2>
        <RunStatusTag v-if="shown" :status="shown.run.status" />
      </div>
    </template>
    <div v-loading="load.loading" class="run-detail">
      <template v-if="shown">
        <RunReadouts :elapsed-ms="shown.run.elapsed_ms" :usage="shown.run.usage" />
        <p v-if="errorText" class="run-detail__error">{{ errorText }}</p>
      </template>
      <RunStepsTable
        :run-id="runId"
        :steps="shown?.steps ?? []"
        :graph="graph"
        :run-ended="isTerminalStatus(shown?.run.status)"
      />
    </div>
  </ElDrawer>
</template>

<style scoped lang="scss">
.run-detail {
  display: flex;
  flex-direction: column;
  gap: 12px;

  &__head {
    display: flex;
    flex: 1;
    flex-wrap: wrap;
    gap: 8px;
    align-items: center;
    min-width: 0;
  }

  &__title {
    margin: 0;
    font-size: 18px;
    font-weight: 600;
    line-height: 1.4;
    color: var(--ap-text-primary);
  }

  &__error {
    margin: 0;
    font-size: 13px;
    color: var(--el-color-danger);
  }
}
</style>
