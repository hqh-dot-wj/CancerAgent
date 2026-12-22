<script setup lang="ts">
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import type { UsageTotalsOut } from '@/api/modelHubUsage';
import { formatCost, formatCount, formatFailureRate } from './usageFormat';
import { useUsageLabels } from './useUsageLabels';

/**
 * 读数行：调用次数、失败率、输入 Token、输出 Token、费用（元）、P95 延迟。只写指标名和数值；
 * 还没加载到（或加载失败）时数值显示「—」。
 */
const props = defineProps<{
  totals?: UsageTotalsOut | null;
}>();

const { t } = useI18n();
const { latencyText } = useUsageLabels();

const items = computed(() => {
  const totals = props.totals ?? undefined;
  return [
    { key: 'calls', value: formatCount(totals?.calls) },
    { key: 'failureRate', value: formatFailureRate(totals?.failed_calls, totals?.calls) },
    { key: 'inputTokens', value: formatCount(totals?.input_tokens) },
    { key: 'outputTokens', value: formatCount(totals?.output_tokens) },
    { key: 'cost', value: formatCost(totals?.cost_cny) },
    { key: 'p95', value: latencyText(totals?.p95_latency_ms) },
  ];
});
</script>

<template>
  <dl class="usage-readouts">
    <div v-for="item in items" :key="item.key" class="usage-readouts__item">
      <dt class="usage-readouts__name">{{ t(`modelUsage.readouts.${item.key}`) }}</dt>
      <dd class="usage-readouts__value">{{ item.value }}</dd>
    </div>
  </dl>
</template>

<style scoped lang="scss">
.usage-readouts {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(140px, 1fr));
  gap: 12px;
  margin: 0 0 16px;

  &__item {
    padding: 12px 16px;
    background: var(--el-bg-color);
    border: 1px solid var(--el-border-color-lighter);
    border-radius: 6px;
  }

  &__name {
    font-size: 13px;
    color: var(--ap-text-secondary);
  }

  &__value {
    margin: 4px 0 0;
    font-size: 20px;
    font-weight: 600;
    font-variant-numeric: tabular-nums;
    color: var(--ap-text-primary);
  }
}
</style>
