<script setup lang="ts">
import { EMPTY_VALUE, formatDateTime } from '@agent-platform/shared';
import { ElTableColumn } from 'element-plus';
import { watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { listUsageRecords, type UsageFilters, type UsageRecordOut } from '@/api/modelHubUsage';
import CursorTable from '@/components/common/CursorTable.vue';
import { useCursorList } from '@/composables/useCursorList';
import { formatCost, formatCount } from './usageFormat';
import UsageRecordStatus from './UsageRecordStatus.vue';
import { useUsageLabels } from './useUsageLabels';

/**
 * 明细表（要 model.manage，没有时父组件不渲染它，也就不请求）：按时间倒序翻页，计数在分页条。
 * 知识库显示库名，库已删除时退回 id；用户本人显示「我」，其余显示姓名。
 */
const props = defineProps<{
  filters: UsageFilters;
}>();

const { t } = useI18n();
const { purposeLabel, userLabel, trackUsers, latencyText } = useUsageLabels();

const list = useCursorList((cursor) => listUsageRecords({ ...props.filters, cursor }));
trackUsers(() => list.items.map((record) => record.user_id));

watch(
  () => JSON.stringify(props.filters),
  () => void list.reset(),
);

function rowKey(record: UsageRecordOut): string {
  return record.id;
}

/** 模型被删或没解析到模型（路由不存在）时退回 id、请求的别名 */
function modelText(record: Partial<UsageRecordOut>): string {
  return record.model_label || record.model_id || record.requested_target || EMPTY_VALUE;
}

function tokensText(record: Partial<UsageRecordOut>): string {
  return `${formatCount(record.input_tokens)} / ${formatCount(record.output_tokens)}`;
}
</script>

<template>
  <CursorTable :list="list" :empty-text="t('modelUsage.empty')" :row-key="rowKey">
    <!-- @vue-generic {UsageRecordOut} -->
    <ElTableColumn :label="t('modelUsage.columns.time')" width="172">
      <template #default="{ row }">{{ formatDateTime(row.created_at) }}</template>
    </ElTableColumn>
    <!-- @vue-generic {UsageRecordOut} -->
    <ElTableColumn :label="t('modelUsage.columns.model')" min-width="160" show-overflow-tooltip>
      <template #default="{ row }">{{ modelText(row) }}</template>
    </ElTableColumn>
    <!-- @vue-generic {UsageRecordOut} -->
    <ElTableColumn :label="t('modelUsage.columns.purpose')" min-width="110">
      <template #default="{ row }">{{ purposeLabel(row.purpose) }}</template>
    </ElTableColumn>
    <!-- @vue-generic {UsageRecordOut} -->
    <ElTableColumn :label="t('modelUsage.columns.kb')" min-width="140" show-overflow-tooltip>
      <template #default="{ row }">{{ row.kb_name || row.kb_id || EMPTY_VALUE }}</template>
    </ElTableColumn>
    <!-- @vue-generic {UsageRecordOut} -->
    <ElTableColumn :label="t('modelUsage.columns.user')" min-width="120" show-overflow-tooltip>
      <template #default="{ row }">{{ userLabel(row.user_id) }}</template>
    </ElTableColumn>
    <!-- @vue-generic {UsageRecordOut} -->
    <ElTableColumn :label="t('modelUsage.columns.tokens')" align="right" min-width="140">
      <template #default="{ row }">{{ tokensText(row) }}</template>
    </ElTableColumn>
    <!-- @vue-generic {UsageRecordOut} -->
    <ElTableColumn :label="t('modelUsage.columns.cost')" align="right" min-width="90">
      <template #default="{ row }">{{ formatCost(row.cost_cny) }}</template>
    </ElTableColumn>
    <!-- @vue-generic {UsageRecordOut} -->
    <ElTableColumn :label="t('modelUsage.columns.latency')" align="right" min-width="90">
      <template #default="{ row }">{{ latencyText(row.latency_ms) }}</template>
    </ElTableColumn>
    <!-- @vue-generic {UsageRecordOut} -->
    <ElTableColumn :label="t('modelUsage.columns.status')" width="90">
      <template #default="{ row }"><UsageRecordStatus :record="row" /></template>
    </ElTableColumn>
  </CursorTable>
</template>
