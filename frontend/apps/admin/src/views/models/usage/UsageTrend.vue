<script setup lang="ts">
import { ElRadioButton, ElRadioGroup, vLoading } from 'element-plus';
import { computed, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import type { UsageTrendOut, UsageTrendPointOut } from '@/api/modelHubUsage';
import TrendChart from '@/components/common/TrendChart.vue';
import {
  bucketLabel,
  bucketTitle,
  formatCompactCount,
  formatCost,
  formatCount,
} from './usageFormat';

/**
 * 趋势：单序列柱状图，一次只画一个指标，在「调用次数 / 费用 / Token」之间切换；
 * Token 是输入加输出。整段时间都没有调用时显示「暂无调用」。
 */
const props = defineProps<{
  trend?: UsageTrendOut | null;
  loading?: boolean;
}>();

type Metric = 'calls' | 'cost' | 'tokens';

interface MetricSpec {
  value(point: UsageTrendPointOut): number;
  format(value: number): string;
  formatTick(value: number): string;
}

const METRICS: readonly Metric[] = ['calls', 'cost', 'tokens'];

const SPECS: Record<Metric, MetricSpec> = {
  calls: { value: (point) => point.calls, format: formatCount, formatTick: formatCompactCount },
  cost: { value: (point) => point.cost_cny, format: formatCost, formatTick: formatCost },
  tokens: {
    value: (point) => point.input_tokens + point.output_tokens,
    format: formatCount,
    formatTick: formatCompactCount,
  },
};

const { t } = useI18n();
const metric = ref<Metric>('calls');

const spec = computed(() => SPECS[metric.value]);
/** 一次调用都没有时不画，交给空态 */
const points = computed(() => {
  const all = props.trend?.points ?? [];
  return all.some((point) => point.calls > 0) ? all : [];
});
const granularity = computed(() => props.trend?.granularity ?? 'day');
const labels = computed(() =>
  points.value.map((point) => bucketLabel(point.bucket_start, granularity.value)),
);
const titles = computed(() =>
  points.value.map((point) => bucketTitle(point.bucket_start, granularity.value)),
);
const series = computed(() => [
  {
    name: t(`modelUsage.metrics.${metric.value}`),
    values: points.value.map((point) => spec.value.value(point)),
  },
]);
</script>

<template>
  <section class="usage-trend">
    <div class="usage-trend__toolbar">
      <ElRadioGroup v-model="metric" class="usage-trend__metric" size="small">
        <ElRadioButton v-for="item in METRICS" :key="item" :value="item">
          {{ t(`modelUsage.metrics.${item}`) }}
        </ElRadioButton>
      </ElRadioGroup>
    </div>
    <div v-loading="loading" class="usage-trend__chart">
      <TrendChart
        :labels="labels"
        :titles="titles"
        :series="series"
        :format="spec.format"
        :format-tick="spec.formatTick"
        :empty-text="t('modelUsage.empty')"
      />
    </div>
  </section>
</template>

<style scoped lang="scss">
.usage-trend {
  padding: 12px 16px;
  margin-bottom: 16px;
  background: var(--el-bg-color);
  border: 1px solid var(--el-border-color-lighter);
  border-radius: 6px;

  &__toolbar {
    display: flex;
    justify-content: flex-end;
    margin-bottom: 8px;
  }
}
</style>
