<script setup lang="ts">
import { useCan } from '@agent-platform/auth';
import { computed, ref, shallowRef, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import {
  getUsageSummary,
  getUsageTrend,
  type UsageSummaryOut,
  type UsageTrendOut,
} from '@/api/modelHubUsage';
import { showProblem } from '@/api/problem';
import PageHeader from '@/components/common/PageHeader.vue';
import { useLatestLoad } from '@/composables/useLatestLoad';
import UsageFilters from './UsageFilters.vue';
import UsageGroupTable from './UsageGroupTable.vue';
import {
  browserTimeZone,
  buildUsageFilters,
  defaultFilterValues,
  granularityOf,
  type UsageFilterValues,
  type UsagePick,
  withDimension,
} from './usageQuery';
import UsageReadouts from './UsageReadouts.vue';
import UsageRecordTable from './UsageRecordTable.vue';
import UsageTrend from './UsageTrend.vue';

/**
 * 模型用量页（要 model.read，docs/design/model-hub-v2.md 第 7.1 节）：筛选、读数、趋势、汇总、明细。
 * 按知识库、用户、凭据分组、供应商筛选和明细要 model.manage：没有时不渲染，也就不请求。
 * 读数和趋势一起加载，失败时弹一次错误（如时间范围过长）；汇总和明细的失败显示在表格里。
 */
defineOptions({ name: 'ModelUsageView' });

const { t } = useI18n();
const { has } = useCan();
const canManage = computed(() => has('model.manage'));
const values = ref<UsageFilterValues>(defaultFilterValues());
const filters = computed(() => buildUsageFilters(values.value));
const summary = shallowRef<UsageSummaryOut | null>(null);
const trend = shallowRef<UsageTrendOut | null>(null);
const overview = useLatestLoad({ onError: showProblem });

function loadOverview(): void {
  const query = filters.value;
  const trendQuery = {
    ...query,
    granularity: granularityOf(values.value.range),
    tz: browserTimeZone(),
  };
  void overview.run(
    (signal) => Promise.all([getUsageSummary(query, signal), getUsageTrend(trendQuery, signal)]),
    ([nextSummary, nextTrend]) => {
      summary.value = nextSummary;
      trend.value = nextTrend;
    },
  );
}

// 比较序列化后的条件：筛选条每次改动都会换一个新对象
watch(() => JSON.stringify(filters.value), loadOverview, { immediate: true });

function pick(choice: UsagePick): void {
  values.value = withDimension(values.value, choice.dimension, choice.value, choice.label);
}
</script>

<template>
  <div class="usage-view">
    <PageHeader :title="t('menus.modelUsage')" />
    <UsageFilters v-model="values" :can-manage="canManage" />
    <UsageReadouts :totals="overview.failed ? null : summary" />
    <UsageTrend :trend="overview.failed ? null : trend" :loading="overview.loading" />
    <section class="usage-view__section">
      <!-- 只有一张表时不加区块标题 -->
      <h2 v-if="canManage" class="usage-view__title">{{ t('modelUsage.sections.groups') }}</h2>
      <UsageGroupTable :filters="filters" :can-manage="canManage" @pick="pick" />
    </section>
    <section v-if="canManage" class="usage-view__section">
      <h2 class="usage-view__title">{{ t('modelUsage.sections.records') }}</h2>
      <UsageRecordTable :filters="filters" />
    </section>
  </div>
</template>

<style scoped lang="scss">
.usage-view {
  &__section + &__section {
    margin-top: 24px;
  }

  &__title {
    margin: 0 0 12px;
    font-size: 15px;
    font-weight: 600;
    line-height: 1.4;
    color: var(--ap-text-primary);
  }
}
</style>
