<script setup lang="ts">
import { formatDateTime } from '@agent-platform/shared';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import type { EvalMetricsOut, EvalRunBriefOut } from '@/api/knowledgeRetrieval';
import EmptyState from '@/components/common/EmptyState.vue';
import { mrr, percent, signedDelta } from './evalFormat';

/**
 * 最近一次成功作业的读数：指标名 + 数值，比例用百分比；
 * 有上一次成功的作业时，三项指标的副标题写「较上次 +3.3%」。
 */
const props = defineProps<{
  run?: EvalRunBriefOut;
  previous?: EvalRunBriefOut;
}>();

const { t } = useI18n();

type MetricKey = 'recall_at_5' | 'mrr' | 'vector_recall_at_5';

interface Readout {
  key: string;
  label: string;
  value: string;
  delta?: string;
}

function metricReadout(metrics: EvalMetricsOut, key: MetricKey): Omit<Readout, 'key' | 'label'> {
  const kind = key === 'mrr' ? 'mrr' : 'ratio';
  const value = kind === 'mrr' ? mrr(metrics[key]) : percent(metrics[key]);
  const before = props.previous?.metrics?.[key];
  if (before === undefined || before === null) {
    return { value };
  }
  return {
    value,
    delta: t('kbRetrieval.runs.delta', { delta: signedDelta(metrics[key] - before, kind) }),
  };
}

const readouts = computed<Readout[]>(() => {
  const run = props.run;
  const metrics = run?.metrics;
  if (!run || !metrics) {
    return [];
  }
  const metricItems: [string, MetricKey, string][] = [
    ['recall', 'recall_at_5', t('kbRetrieval.runs.recall')],
    ['mrr', 'mrr', t('kbRetrieval.runs.mrr')],
    ['vectorRecall', 'vector_recall_at_5', t('kbRetrieval.runs.vectorRecall')],
  ];
  return [
    ...metricItems.map(([key, field, label]) => ({
      key,
      label,
      ...metricReadout(metrics, field),
    })),
    {
      key: 'evaluated',
      label: t('kbRetrieval.runs.evaluated'),
      value: `${metrics.evaluated_count} / ${metrics.case_count}`,
    },
    {
      key: 'time',
      label: t('kbRetrieval.runs.time'),
      value: formatDateTime(run.finished_at ?? run.created_at),
    },
  ];
});
</script>

<template>
  <EmptyState v-if="readouts.length === 0" :text="t('kbRetrieval.runs.noResult')" />
  <dl v-else class="eval-readouts">
    <div v-for="item in readouts" :key="item.key" class="eval-readouts__item">
      <dt class="eval-readouts__label">{{ item.label }}</dt>
      <dd class="eval-readouts__value">{{ item.value }}</dd>
      <dd v-if="item.delta" class="eval-readouts__delta">{{ item.delta }}</dd>
    </div>
  </dl>
</template>

<style scoped lang="scss">
.eval-readouts {
  display: flex;
  flex-wrap: wrap;
  gap: 16px 40px;
  margin: 0;

  &__item {
    display: flex;
    flex-direction: column;
    gap: 4px;
  }

  &__label {
    font-size: 13px;
    color: var(--ap-text-secondary);
  }

  &__value {
    margin: 0;
    font-size: 20px;
    font-weight: 600;
    font-variant-numeric: tabular-nums;
    color: var(--ap-text-primary);
  }

  &__delta {
    margin: 0;
    font-size: 12px;
    font-variant-numeric: tabular-nums;
    color: var(--ap-text-secondary);
  }
}
</style>
