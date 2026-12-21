<script setup lang="ts">
import { EMPTY_VALUE } from '@agent-platform/shared';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import type { MigrationOut } from '@/api/knowledgeSpaces';
import StatusTag from '@/components/common/StatusTag.vue';
import { evalMetrics, formatMetric } from './migrationRules';

/** 新旧两组评测指标：旧 → 新，新值按是否达标着色；没有评测结果时显示占位符 */
const props = defineProps<{
  migration: Pick<MigrationOut, 'eval_report' | 'eval_passed'>;
}>();

const { t } = useI18n();
const metrics = computed(() => evalMetrics(props.migration));
</script>

<template>
  <div v-if="metrics.length" class="migration-eval">
    <div v-for="metric in metrics" :key="metric.key" class="migration-eval__row">
      <span class="migration-eval__name">{{ t(`kbSpaces.metrics.${metric.key}`) }}</span>
      <span>{{ formatMetric(metric.before) }}</span>
      <span class="migration-eval__arrow">→</span>
      <StatusTag :tone="metric.tone" :label="formatMetric(metric.after)" />
    </div>
  </div>
  <span v-else>{{ EMPTY_VALUE }}</span>
</template>

<style scoped lang="scss">
.migration-eval {
  display: flex;
  flex-direction: column;
  gap: 4px;

  &__row {
    display: flex;
    gap: 6px;
    align-items: center;
    font-variant-numeric: tabular-nums;
  }

  &__name {
    min-width: 64px;
    color: var(--ap-text-secondary);
  }

  &__arrow {
    color: var(--ap-text-secondary);
  }
}
</style>
