<script setup lang="ts">
import { formatDateTime } from '@agent-platform/shared';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import type { EvalRunBriefOut } from '@/api/knowledgeRetrieval';
import TrendChart from '@/components/common/TrendChart.vue';
import type { TrendSeries } from '@/components/common/trendChart';
import { mrr } from './evalFormat';

/**
 * 评测趋势：最近的成功作业（最多 20 次，按时间从旧到新），Recall@5 和 MRR 两条线。
 * 两项都是 0 到 1，共用一根纵轴，按三位小数显示。
 */
const props = defineProps<{
  /** 成功的作业，最近的在前 */
  runs: readonly EvalRunBriefOut[];
}>();

const { t } = useI18n();

/** 横轴只写月-日 时:分；完整时间放悬停提示的标题里 */
const SHORT_FROM = 5;
const SHORT_TO = 16;

const ordered = computed(() => [...props.runs].filter((run) => run.metrics).reverse());
const titles = computed(() =>
  ordered.value.map((run) => formatDateTime(run.finished_at ?? run.created_at)),
);
const labels = computed(() => titles.value.map((title) => title.slice(SHORT_FROM, SHORT_TO)));
const series = computed<TrendSeries[]>(() => [
  {
    name: t('kbRetrieval.runs.recall'),
    values: ordered.value.map((run) => run.metrics?.recall_at_5 ?? null),
  },
  { name: t('kbRetrieval.runs.mrr'), values: ordered.value.map((run) => run.metrics?.mrr ?? null) },
]);
</script>

<template>
  <TrendChart
    class="eval-trend"
    kind="line"
    :labels="labels"
    :titles="titles"
    :series="series"
    :format="mrr"
  />
</template>
