<script setup lang="ts">
import { EMPTY_VALUE, formatDateTime } from '@agent-platform/shared';
import { ElTableColumn } from 'element-plus';
import { useI18n } from 'vue-i18n';
import type { EvalRunBriefOut } from '@/api/knowledgeRetrieval';
import CursorTable from '@/components/common/CursorTable.vue';
import StatusTag from '@/components/common/StatusTag.vue';
import type { CursorList } from '@/composables/useCursorList';
import { useSessionStore } from '@/stores/session';
import { mrr, percent, RUN_TONE, runErrorText } from './evalFormat';

/** 评测作业历史：点行打开逐条结果 */
defineProps<{
  list: CursorList<EvalRunBriefOut>;
}>();

const emit = defineEmits<{
  open: [run: EvalRunBriefOut];
}>();

const { t, te } = useI18n();
const session = useSessionStore();

function requester(userId: string | undefined): string {
  if (!userId) {
    return EMPTY_VALUE;
  }
  return userId === session.me?.user.id ? t('kbRetrieval.runs.me') : userId;
}

function failure(run: Partial<EvalRunBriefOut>): string {
  return run.status === 'failed' ? runErrorText(run.error_code, { t, te }) : '';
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
      <ElTableColumn :label="t('kbRetrieval.runs.time')" width="180">
        <template #default="{ row }">{{ formatDateTime(row.created_at) }}</template>
      </ElTableColumn>
      <!-- @vue-generic {EvalRunBriefOut} -->
      <ElTableColumn :label="t('kbRetrieval.runs.status')" min-width="200">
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
      <ElTableColumn :label="t('kbRetrieval.runs.recall')" width="110">
        <template #default="{ row }">{{ percent(row.metrics?.recall_at_5) }}</template>
      </ElTableColumn>
      <!-- @vue-generic {EvalRunBriefOut} -->
      <ElTableColumn :label="t('kbRetrieval.runs.mrr')" width="100">
        <template #default="{ row }">{{ mrr(row.metrics?.mrr) }}</template>
      </ElTableColumn>
      <!-- @vue-generic {EvalRunBriefOut} -->
      <ElTableColumn :label="t('kbRetrieval.runs.requestedBy')" min-width="140">
        <template #default="{ row }">{{ requester(row.requested_by) }}</template>
      </ElTableColumn>
    </CursorTable>
  </div>
</template>

<style scoped lang="scss">
.eval-run-table {
  :deep(.el-table__row) {
    cursor: pointer;
  }

  &__status {
    display: inline-flex;
    gap: 8px;
    align-items: center;
  }

  &__error {
    font-size: 12px;
    color: var(--el-color-danger);
  }
}
</style>
