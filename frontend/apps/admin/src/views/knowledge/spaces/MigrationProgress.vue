<script setup lang="ts">
import { ElProgress } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import type { MigrationOut } from '@/api/knowledgeSpaces';
import { etaParts, progressPercent, sweepShown } from './migrationRules';

/**
 * 换模型进度：进度条，下面写「已完成 1200 / 5000」；回填中再写速率和预计剩余，有花费时写花费。
 * 表格列插槽会拿缺字段的空行调一次，字段都可能缺。
 */
const props = defineProps<{
  migration: Partial<MigrationOut>;
}>();

const { t } = useI18n();

const COST_DIGITS = 2;
const SMALL_COST_DIGITS = 4;
const SMALL_COST = 0.01;

const done = computed(() =>
  t('kbSpaces.progress', {
    done: props.migration.done_chunks ?? 0,
    total: props.migration.total_chunks ?? 0,
  }),
);

const backfilling = computed(() => props.migration.status === 'backfilling');

const rate = computed(() => {
  const value = props.migration.rate_per_minute;
  return backfilling.value && typeof value === 'number'
    ? t('kbSpaces.rate', { n: Math.round(value) })
    : '';
});

const eta = computed(() => {
  const value = props.migration.eta_seconds;
  if (!backfilling.value || typeof value !== 'number') {
    return '';
  }
  const parts = etaParts(value);
  if (!parts) {
    return t('kbSpaces.etaUnderMinute');
  }
  return parts.hours > 0
    ? t('kbSpaces.etaHours', { h: parts.hours, m: parts.minutes })
    : t('kbSpaces.eta', { n: parts.minutes });
});

// 不到一分钱的花费多留两位，免得写成 ¥0.00
const cost = computed(() => {
  const value = props.migration.cost_cny;
  if (typeof value !== 'number') {
    return '';
  }
  const digits = value > 0 && value < SMALL_COST ? SMALL_COST_DIGITS : COST_DIGITS;
  return t('kbSpaces.cost', { amount: value.toFixed(digits) });
});

const status = computed(() => (props.migration.status === 'failed' ? 'exception' : undefined));

const sweep = computed(() => {
  const { status: current, sweep_round: round = 0 } = props.migration;
  return current !== undefined && sweepShown({ status: current, sweep_round: round });
});
</script>

<template>
  <div class="migration-progress">
    <ElProgress
      :percentage="progressPercent(migration.done_chunks, migration.total_chunks)"
      :status="status"
      :show-text="false"
    />
    <div class="migration-progress__facts">
      <span>{{ done }}</span>
      <span v-if="rate">{{ rate }}</span>
      <span v-if="eta">{{ eta }}</span>
      <span v-if="cost">{{ cost }}</span>
      <span v-if="sweep">
        {{ t('kbSpaces.sweepRound', { n: migration.sweep_round }) }}
      </span>
    </div>
  </div>
</template>

<style scoped lang="scss">
.migration-progress__facts {
  display: flex;
  flex-wrap: wrap;
  gap: 2px 8px;
  margin-top: 4px;
  font-size: 12px;
  font-variant-numeric: tabular-nums;
  color: var(--ap-text-secondary);
}
</style>
