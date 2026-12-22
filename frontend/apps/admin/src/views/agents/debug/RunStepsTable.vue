<script setup lang="ts">
import { EMPTY_VALUE } from '@agent-platform/shared';
import { ElIcon, ElTable, ElTableColumn } from 'element-plus';
import { type Component, computed } from 'vue';
import { useI18n } from 'vue-i18n';
import type { RunStepOut } from '@/api/agentRuns';
import type { Graph } from '@/workflow/dsl/types';
import { nodeRegistry } from '@/workflow/nodes/registry';
import RunStatusTag from './RunStatusTag.vue';
import { clockTime, orderSteps, type StepRow } from './runFormat';
import { useNodeName, useRunText } from './runText';
import StepDetail from './StepDetail.vue';

/**
 * 运行的步骤（admin-agent-v1.md 第 5.5 节，GET /runs/{id}/steps）：节点（图标和名称）、状态、耗时、token、
 * 开始时间。容器内的步骤缩进在容器的步骤下面，写「第 n 轮」；重试过的写「第 n 次」。
 * 展开一行看输入、输出的预览和错误。列插槽可能拿到缺字段的行，这里都要接住。
 */
const props = defineProps<{
  runId: string;
  steps: readonly RunStepOut[];
  /** 当前草稿：节点名取它的 title */
  graph: Graph | null;
  /** 运行已经结束：还停着的步骤里等确认的调用按未执行显示 */
  runEnded?: boolean;
}>();

const INDENT_PX = 20;

const { t } = useI18n();
const text = useRunText();
const nodeName = useNodeName(() => props.graph);
const rows = computed(() => orderSteps(props.steps));

function iconOf(row: Partial<StepRow>): Component | undefined {
  return row.node_type ? nodeRegistry.lookup(row.node_type)?.icon : undefined;
}

function indent(row: Partial<StepRow>): Record<string, string> {
  return { paddingLeft: `${(row.depth ?? 0) * INDENT_PX}px` };
}

function tokens(row: Partial<StepRow>): string {
  const pair = row.tokens;
  if (!pair || (pair.input === 0 && pair.output === 0)) {
    return EMPTY_VALUE;
  }
  return t('agentRuns.steps.tokenPair', {
    input: text.count(pair.input),
    output: text.count(pair.output),
  });
}
</script>

<template>
  <ElTable class="run-steps" :data="rows" row-key="id" :empty-text="t('agentRuns.steps.empty')">
    <!-- @vue-generic {StepRow} -->
    <ElTableColumn type="expand">
      <template #default="{ row }">
        <div class="run-steps__detail">
          <StepDetail :run-id="runId" :step="row" :run-ended="runEnded" />
        </div>
      </template>
    </ElTableColumn>
    <!-- @vue-generic {StepRow} -->
    <ElTableColumn :label="t('agentRuns.steps.node')" min-width="220">
      <template #default="{ row }">
        <span class="run-steps__node" :style="indent(row)">
          <ElIcon v-if="iconOf(row)" class="run-steps__icon">
            <component :is="iconOf(row)" />
          </ElIcon>
          <span class="run-steps__name">{{ nodeName(row.node_id, row.node_type) }}</span>
          <span v-if="typeof row.iteration_index === 'number'" class="run-steps__extra">
            {{ t('agentRuns.steps.iteration', { n: row.iteration_index + 1 }) }}
          </span>
          <span v-if="row.attempt > 1" class="run-steps__extra">
            {{ t('agentRuns.steps.attempt', { n: row.attempt }) }}
          </span>
        </span>
      </template>
    </ElTableColumn>
    <!-- @vue-generic {StepRow} -->
    <ElTableColumn :label="t('agentRuns.steps.status')" width="96">
      <template #default="{ row }">
        <RunStatusTag v-if="row.status" :status="row.status" />
      </template>
    </ElTableColumn>
    <!-- @vue-generic {StepRow} -->
    <ElTableColumn :label="t('agentRuns.steps.elapsed')" width="96">
      <template #default="{ row }">{{ text.duration(row.elapsed_ms) }}</template>
    </ElTableColumn>
    <!-- @vue-generic {StepRow} -->
    <ElTableColumn :label="t('agentRuns.steps.tokens')" width="128">
      <template #default="{ row }">{{ tokens(row) }}</template>
    </ElTableColumn>
    <!-- @vue-generic {StepRow} -->
    <ElTableColumn :label="t('agentRuns.steps.startedAt')" width="96">
      <template #default="{ row }">{{ clockTime(row.started_at) }}</template>
    </ElTableColumn>
  </ElTable>
</template>

<style scoped lang="scss">
.run-steps {
  // 展开的内容和节点名对齐
  &__detail {
    padding: 4px 16px 8px 48px;
  }

  &__node {
    display: inline-flex;
    flex-wrap: wrap;
    gap: 6px;
    align-items: center;
  }

  &__icon {
    color: var(--ap-text-secondary);
  }

  &__name {
    color: var(--ap-text-primary);
  }

  &__extra {
    font-size: 12px;
    color: var(--ap-text-secondary);
  }
}
</style>
