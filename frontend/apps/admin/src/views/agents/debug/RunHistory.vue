<script setup lang="ts">
import { formatDateTime } from '@agent-platform/shared';
import { ElTableColumn } from 'element-plus';
import { computed, shallowRef } from 'vue';
import { useI18n } from 'vue-i18n';
import type { AgentOut } from '@/api/agents';
import { type DebugRunListItem, listDebugRuns } from '@/api/agentRuns';
import CursorTable from '@/components/common/CursorTable.vue';
import { useCursorList } from '@/composables/useCursorList';
import { useInterval } from '@/composables/useInterval';
import type { Graph } from '@/workflow/dsl/types';
import HistoryRun from './HistoryRun.vue';
import RunStatusTag from './RunStatusTag.vue';
import { isTerminalStatus } from './runFormat';
import { useNodeName, useRunText } from './runText';

/**
 * 运行历史（admin-agent-v1.md 第 5.8 节）：自己在这个智能体上的调试运行，新的在前，游标分页；
 * 每行是时间、方式、状态、耗时。点一行显示那次的回答或输出。列表里有没结束的运行时定时刷新。
 */
const props = defineProps<{
  agent: AgentOut;
  /** 当前草稿：单节点、从某节点开始的方式里写节点名 */
  graph: Graph | null;
}>();

const emit = defineEmits<{ detail: [runId: string] }>();

const POLL_MS = 3000;

const { t } = useI18n();
const text = useRunText();
const nodeName = useNodeName(() => props.graph);
const list = useCursorList((cursor) => listDebugRuns(props.agent.id, { cursor }));
const selected = shallowRef<DebugRunListItem | null>(null);
const hasActive = computed(() => list.items.some((item) => !isTerminalStatus(item.status)));

useInterval(() => list.refresh(), POLL_MS, { active: () => hasActive.value && !selected.value });

function modeText(item: Partial<DebugRunListItem>): string {
  return item.mode
    ? t(`agentRuns.history.modes.${item.mode}`, { name: nodeName(item.node_id) })
    : '';
}

function select(item: DebugRunListItem): void {
  selected.value = item;
}

// 看那次运行时列表不轮询，回来时刷新一次（看着的那次可能已经结束）
function back(): void {
  selected.value = null;
  void list.refresh();
}

function openDetail(): void {
  if (selected.value) {
    emit('detail', selected.value.id);
  }
}
</script>

<template>
  <div class="run-history">
    <HistoryRun
      v-if="selected"
      :key="selected.id"
      :item="selected"
      :kind="agent.kind"
      @back="back"
      @detail="openDetail"
    />
    <CursorTable
      v-else
      :list="list"
      :empty-text="t('agentRuns.history.empty')"
      row-key="id"
      @row-click="select"
    >
      <!-- @vue-generic {DebugRunListItem} -->
      <ElTableColumn :label="t('agentRuns.history.time')" min-width="150">
        <template #default="{ row }">{{ formatDateTime(row.created_at) }}</template>
      </ElTableColumn>
      <!-- @vue-generic {DebugRunListItem} -->
      <ElTableColumn :label="t('agentRuns.history.mode')" min-width="90">
        <template #default="{ row }">{{ modeText(row) }}</template>
      </ElTableColumn>
      <!-- @vue-generic {DebugRunListItem} -->
      <ElTableColumn :label="t('agentRuns.history.status')" width="84">
        <template #default="{ row }">
          <RunStatusTag v-if="row.status" :status="row.status" />
        </template>
      </ElTableColumn>
      <!-- @vue-generic {DebugRunListItem} -->
      <ElTableColumn :label="t('agentRuns.history.elapsed')" width="84">
        <template #default="{ row }">{{ text.duration(row.elapsed_ms) }}</template>
      </ElTableColumn>
    </CursorTable>
  </div>
</template>

<style scoped lang="scss">
.run-history {
  height: 100%;
  min-height: 0;
  padding: 16px;
  overflow-y: auto;

  :deep(.el-table__row) {
    cursor: pointer;
  }
}
</style>
