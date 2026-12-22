<script setup lang="ts">
import {
  ElButton,
  ElRadioButton,
  ElRadioGroup,
  ElTable,
  ElTableColumn,
  vLoading,
} from 'element-plus';
import { computed, ref, shallowRef, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import {
  getUsageGroups,
  UNLABELED_PURPOSE,
  type UsageFilters,
  type UsageGroupRowOut,
  type UsageGroupsOut,
  type UsageTotalsOut,
} from '@/api/modelHubUsage';
import EmptyState from '@/components/common/EmptyState.vue';
import { useLatestLoad } from '@/composables/useLatestLoad';
import { formatCost, formatCount, formatFailureRate } from './usageFormat';
import {
  MANAGE_DIMENSIONS,
  READ_DIMENSIONS,
  type UsageDimension,
  type UsagePick,
} from './usageQuery';
import { useUsageLabels } from './useUsageLabels';

/**
 * 汇总表：按维度分组的用量，按费用、调用数降序，前 50 组以外合并成「其他」。
 * 知识库、用户、凭据三个维度要 model.manage，没有时不出现、也不请求。
 * 点一行就把这个维度的值加进筛选（pick）；「其他」和取值为空的行（用途除外）不能点。
 */
const props = defineProps<{
  filters: UsageFilters;
  canManage: boolean;
}>();

const emit = defineEmits<{
  pick: [pick: UsagePick];
}>();

interface GroupRow extends UsageTotalsOut {
  rowKey: string;
  name: string;
  pick: UsagePick | null;
}

const { t } = useI18n();
const { groupName, trackUsers, latencyText } = useUsageLabels();
const groupBy = ref<UsageDimension>('model');
const result = shallowRef<UsageGroupsOut | null>(null);
const load = useLatestLoad();
trackUsers(() =>
  result.value?.group_by === 'user' ? result.value.items.map((item) => item.key) : [],
);

const dimensions = computed(() =>
  props.canManage ? [...READ_DIMENSIONS, ...MANAGE_DIMENSIONS] : READ_DIMENSIONS,
);

/** 用途为空时可以按「未标注」筛选，其余维度没有表示空值的筛选参数 */
function pickOf(dimension: UsageDimension, row: UsageGroupRowOut): UsagePick | null {
  const value = row.key ?? (dimension === 'purpose' ? UNLABELED_PURPOSE : null);
  return value ? { dimension, value, label: groupName(dimension, row) } : null;
}

const rows = computed<GroupRow[]>(() => {
  const data = result.value;
  if (!data) {
    return [];
  }
  const dimension = data.group_by as UsageDimension;
  const items = data.items.map((item, index) => ({
    ...item,
    rowKey: `${index}:${item.key ?? ''}`,
    name: groupName(dimension, item),
    pick: pickOf(dimension, item),
  }));
  if (!data.others) {
    return items;
  }
  return [...items, { ...data.others, rowKey: 'others', name: t('modelUsage.others'), pick: null }];
});

function reload(): void {
  const query = { ...props.filters, group_by: groupBy.value };
  void load.run(
    (signal) => getUsageGroups(query, signal),
    (next) => {
      result.value = next;
    },
  );
}

watch(() => [JSON.stringify(props.filters), groupBy.value], reload, { immediate: true });

function onRowClick(row: GroupRow): void {
  if (row.pick) {
    emit('pick', row.pick);
  }
}

function rowClassName({ row }: { row: GroupRow }): string {
  return row.pick ? 'is-pickable' : '';
}
</script>

<template>
  <div class="usage-groups">
    <ElRadioGroup v-model="groupBy" class="usage-groups__dimension" size="small">
      <ElRadioButton v-for="dimension in dimensions" :key="dimension" :value="dimension">
        {{ t(`modelUsage.dimensions.${dimension}`) }}
      </ElRadioButton>
    </ElRadioGroup>
    <ElTable
      v-loading="load.loading"
      class="usage-groups__table"
      :data="rows"
      row-key="rowKey"
      :row-class-name="rowClassName"
      @row-click="onRowClick"
    >
      <!-- @vue-generic {GroupRow} -->
      <ElTableColumn :label="t('modelUsage.columns.name')" min-width="200">
        <template #default="{ row }">{{ row.name }}</template>
      </ElTableColumn>
      <!-- @vue-generic {GroupRow} -->
      <ElTableColumn :label="t('modelUsage.columns.calls')" align="right" min-width="100">
        <template #default="{ row }">{{ formatCount(row.calls) }}</template>
      </ElTableColumn>
      <!-- @vue-generic {GroupRow} -->
      <ElTableColumn :label="t('modelUsage.columns.failureRate')" align="right" min-width="90">
        <template #default="{ row }">{{ formatFailureRate(row.failed_calls, row.calls) }}</template>
      </ElTableColumn>
      <!-- @vue-generic {GroupRow} -->
      <ElTableColumn :label="t('modelUsage.columns.inputTokens')" align="right" min-width="120">
        <template #default="{ row }">{{ formatCount(row.input_tokens) }}</template>
      </ElTableColumn>
      <!-- @vue-generic {GroupRow} -->
      <ElTableColumn :label="t('modelUsage.columns.outputTokens')" align="right" min-width="120">
        <template #default="{ row }">{{ formatCount(row.output_tokens) }}</template>
      </ElTableColumn>
      <!-- @vue-generic {GroupRow} -->
      <ElTableColumn :label="t('modelUsage.columns.cost')" align="right" min-width="100">
        <template #default="{ row }">{{ formatCost(row.cost_cny) }}</template>
      </ElTableColumn>
      <!-- @vue-generic {GroupRow} -->
      <ElTableColumn :label="t('modelUsage.columns.p95')" align="right" min-width="100">
        <template #default="{ row }">{{ latencyText(row.p95_latency_ms) }}</template>
      </ElTableColumn>
      <template #empty>
        <EmptyState v-if="load.failed" :text="t('common.loadFailed')">
          <ElButton link type="primary" @click="reload">{{ t('common.retry') }}</ElButton>
        </EmptyState>
        <EmptyState v-else :text="t('modelUsage.empty')" />
      </template>
    </ElTable>
  </div>
</template>

<style scoped lang="scss">
.usage-groups {
  &__dimension {
    margin-bottom: 12px;
  }

  &__table :deep(.is-pickable) {
    cursor: pointer;
  }
}
</style>
