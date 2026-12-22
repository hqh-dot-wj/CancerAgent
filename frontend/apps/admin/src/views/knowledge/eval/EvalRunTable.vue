<script setup lang="ts">
import { EMPTY_VALUE, formatDateTime } from '@agent-platform/shared';
import { ElTableColumn, ElTooltip } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import type { EvalRunBriefOut } from '@/api/knowledgeRetrieval';
import CursorTable from '@/components/common/CursorTable.vue';
import StatusTag from '@/components/common/StatusTag.vue';
import { useModelCatalog } from '@/components/model';
import type { CursorList } from '@/composables/useCursorList';
import { requestedOptions, useOptionText } from '../retrieval/optionsSummary';
import { mrr, percent, RUN_TONE, runErrorText } from './evalFormat';
import { useDurationText, usePersonName } from './evalText';

/**
 * 评测作业历史：点行打开逐条结果。带自定义参数的作业在时间旁标「自定义参数」，悬停列出参数。
 * 提交人显示姓名，本人显示「我」。
 */
const props = defineProps<{
  list: CursorList<EvalRunBriefOut>;
}>();

const emit = defineEmits<{
  open: [run: EvalRunBriefOut];
}>();

const { t, te } = useI18n();
const catalog = useModelCatalog();
const optionText = useOptionText();
const durationText = useDurationText();
const personName = usePersonName(computed(() => props.list.items.map((run) => run.requested_by)));

function failure(run: Partial<EvalRunBriefOut>): string {
  return run.status === 'failed' ? runErrorText(run.error_code, { t, te }) : '';
}

function customOptions(run: Partial<EvalRunBriefOut>): string {
  return optionText(requestedOptions(run.options))
    .map((item) => `${item.label} ${item.text}`)
    .join(t('kbRetrieval.runs.optionSeparator'));
}

function spaceText(run: Partial<EvalRunBriefOut>): string {
  const spaceId = run.metrics?.space_id;
  return spaceId === undefined ? EMPTY_VALUE : catalog.spaceLabel(spaceId);
}
</script>

<template>
  <div class="eval-run-table">
    <CursorTable
      :list="list"
      :empty-text="t('kbRetrieval.runs.empty')"
      row-key="id"
      @row-click="(row: EvalRunBriefOut) => emit('open', row)"
    >
      <!-- @vue-generic {EvalRunBriefOut} -->
      <ElTableColumn :label="t('kbRetrieval.runs.time')" min-width="200">
        <template #default="{ row }">
          <span class="eval-run-table__time">
            {{ formatDateTime(row.created_at) }}
            <ElTooltip v-if="customOptions(row)" :content="customOptions(row)" placement="top">
              <StatusTag tone="primary" :label="t('kbRetrieval.runs.customOptions')" />
            </ElTooltip>
          </span>
        </template>
      </ElTableColumn>
      <!-- @vue-generic {EvalRunBriefOut} -->
      <ElTableColumn :label="t('kbRetrieval.runs.status')" min-width="160">
        <template #default="{ row }">
          <span v-if="row.status" class="eval-run-table__status">
            <StatusTag
              :tone="RUN_TONE[row.status]"
              :label="t(`knowledge.evalRunStatus.${row.status}`)"
            />
            <span v-if="failure(row)" class="eval-run-table__error">{{ failure(row) }}</span>
          </span>
        </template>
      </ElTableColumn>
      <!-- @vue-generic {EvalRunBriefOut} -->
      <ElTableColumn :label="t('kbRetrieval.runs.recall')" width="100">
        <template #default="{ row }">{{ percent(row.metrics?.recall_at_5) }}</template>
      </ElTableColumn>
      <!-- @vue-generic {EvalRunBriefOut} -->
      <ElTableColumn :label="t('kbRetrieval.runs.mrr')" width="90">
        <template #default="{ row }">{{ mrr(row.metrics?.mrr) }}</template>
      </ElTableColumn>
      <!-- @vue-generic {EvalRunBriefOut} -->
      <ElTableColumn :label="t('kbRetrieval.runs.vectorRecall')" width="150">
        <template #default="{ row }">{{ percent(row.metrics?.vector_recall_at_5) }}</template>
      </ElTableColumn>
      <!-- @vue-generic {EvalRunBriefOut} -->
      <ElTableColumn :label="t('kbRetrieval.runs.space')" min-width="120">
        <template #default="{ row }">{{ spaceText(row) }}</template>
      </ElTableColumn>
      <!-- @vue-generic {EvalRunBriefOut} -->
      <ElTableColumn :label="t('kbRetrieval.runs.duration')" width="110">
        <template #default="{ row }">{{ durationText(row) }}</template>
      </ElTableColumn>
      <!-- @vue-generic {EvalRunBriefOut} -->
      <ElTableColumn :label="t('kbRetrieval.runs.requestedBy')" min-width="120">
        <template #default="{ row }">{{ personName(row.requested_by) }}</template>
      </ElTableColumn>
    </CursorTable>
  </div>
</template>

<style scoped lang="scss">
.eval-run-table {
  :deep(.el-table__row) {
    cursor: pointer;
  }

  &__time,
  &__status {
    display: inline-flex;
    flex-wrap: wrap;
    gap: 8px;
    align-items: center;
  }

  &__error {
    font-size: 12px;
    color: var(--el-color-danger);
  }
}
</style>
