<script setup lang="ts">
import { formatDateTime } from '@agent-platform/shared';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import type { EvalRunBriefOut } from '@/api/knowledgeRetrieval';
import EmptyState from '@/components/common/EmptyState.vue';
import { mrr, percent } from './evalFormat';

/** 最近一次成功作业的读数：指标名 + 数值，比例用百分比 */
const props = defineProps<{
  run?: EvalRunBriefOut;
}>();

const { t } = useI18n();

const readouts = computed(() => {
  const run = props.run;
  const metrics = run?.metrics;
  if (!run || !metrics) {
    return [];
  }
  return [
    { key: 'recall', label: t('kbRetrieval.runs.recall'), value: percent(metrics.recall_at_5) },
    { key: 'mrr', label: t('kbRetrieval.runs.mrr'), value: mrr(metrics.mrr) },
    {
      key: 'vectorRecall',
      label: t('kbRetrieval.runs.vectorRecall'),
      value: percent(metrics.vector_recall_at_5),
    },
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
}
</style>
