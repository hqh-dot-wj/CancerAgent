<script setup lang="ts">
import { vLoading } from 'element-plus';
import { computed, shallowRef, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { getRunVariables, type RunVariableOut, type RunVariablesOut } from '@/api/agentRuns';
import { showProblem } from '@/api/problem';
import EmptyState from '@/components/common/EmptyState.vue';
import { useLatestLoad } from '@/composables/useLatestLoad';
import { useNodeNames } from '@/workflow/controls/labels';
import type { Graph } from '@/workflow/dsl/types';
import { isTerminalStatus } from './runFormat';
import VariableItem from './VariableItem.vue';

/**
 * 变量面板（admin-agent-v1.md 第 5.5 节，GET /runs/{id}/variables）：一次运行的变量池，分组为系统、会话、
 * 各节点（节点名按图取 title，没有时用类型名，已不在草稿里的写节点 id）。变量池在运行结束、暂停时才存下，
 * 所以 status 变成终态或已暂停时拉一次；之前、没有运行时是空态。
 */
const props = defineProps<{
  /** 调试会话里最近一次运行；还没跑过时为 null */
  runId: string | null;
  /** 这次运行现在的状态（随事件更新） */
  status: string | null;
  /** 当前草稿：节点名取它的 title */
  graph: Graph | null;
}>();

interface Group {
  key: string;
  title: string;
  items: readonly RunVariableOut[];
}

const { t } = useI18n();
const names = useNodeNames();
const pool = shallowRef<{ runId: string; variables: RunVariablesOut } | null>(null);
const load = useLatestLoad({ onError: showProblem });

// 结束、暂停时变量池才存下：暂停后接着跑、再结束时要再拉一次
const settledStatus = computed(() =>
  props.status === 'paused' || isTerminalStatus(props.status) ? props.status : null,
);

watch(
  () => [props.runId, settledStatus.value] as const,
  ([runId, status]) => {
    if (runId && status) {
      void load.run(
        (signal) => getRunVariables(runId, signal),
        (variables) => {
          pool.value = { runId, variables };
        },
      );
    }
  },
  { immediate: true },
);

const groups = computed<Group[]>(() => {
  const variables = pool.value?.runId === props.runId ? pool.value.variables : null;
  if (!variables) {
    return [];
  }
  return [
    { key: 'sys', title: names.sourceName(props.graph, 'sys'), items: variables.sys },
    { key: 'conv', title: names.sourceName(props.graph, 'conv'), items: variables.conv },
    ...Object.entries(variables.nodes).map(([nodeId, items]) => ({
      key: `node:${nodeId}`,
      title: names.sourceName(props.graph, nodeId),
      items,
    })),
  ].filter((group) => group.items.length > 0);
});
</script>

<template>
  <div v-loading="load.loading" class="variables-panel">
    <section v-for="group in groups" :key="group.key" class="variables-panel__group">
      <h3 class="variables-panel__title">{{ group.title }}</h3>
      <dl class="variables-panel__items">
        <VariableItem v-for="item in group.items" :key="item.name" :variable="item" />
      </dl>
    </section>
    <EmptyState
      v-if="groups.length === 0 && !load.loading"
      :text="t('agentRuns.variables.empty')"
    />
  </div>
</template>

<style scoped lang="scss">
.variables-panel {
  display: flex;
  flex-direction: column;
  gap: 20px;
  height: 100%;
  min-height: 0;
  padding: 16px;
  overflow-y: auto;

  &__group {
    display: grid;
    gap: 8px;
  }

  &__title {
    margin: 0;
    font-size: 13px;
    font-weight: 600;
    color: var(--ap-text-primary);
  }

  &__items {
    display: grid;
    gap: 12px;
    margin: 0;
  }
}
</style>
