<script setup lang="ts">
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import type { DocumentStage, StageTimingOut } from '@/api/knowledgeDocuments';
import { formatDuration } from './documentFormat';

/**
 * 本次构建各阶段的耗时，按流水线顺序：「解析 12.3 秒」；租约过期重跑过的阶段加「×2」，
 * 还没跑完的写「进行中」。后端新加的阶段排在最后，名称原样显示。
 */
defineOptions({ name: 'StageTimings' });

const props = defineProps<{
  timings: Readonly<Record<string, StageTimingOut>>;
}>();

const STAGE_ORDER: readonly DocumentStage[] = ['parse', 'ocr', 'figure', 'chunk', 'embed'];

interface StageItem {
  stage: string;
  label: string;
  value: string;
  runs?: number;
}

const { t, te } = useI18n();
const translator = { t: (key: string, named: Record<string, unknown>) => t(key, named) };

function stageLabel(stage: string): string {
  const key = `knowledge.stage.${stage}`;
  return te(key) ? t(key) : stage;
}

function rank(stage: string): number {
  const index = STAGE_ORDER.indexOf(stage as DocumentStage);
  return index === -1 ? STAGE_ORDER.length : index;
}

function itemOf(stage: string, timing: StageTimingOut): StageItem {
  const value =
    typeof timing.ms === 'number'
      ? formatDuration(timing.ms, translator)
      : t('kbDocuments.detail.stageRunning');
  return {
    stage,
    label: stageLabel(stage),
    value,
    runs: timing.runs > 1 ? timing.runs : undefined,
  };
}

const items = computed(() =>
  Object.entries(props.timings)
    .sort(([left], [right]) => rank(left) - rank(right))
    .map(([stage, timing]) => itemOf(stage, timing)),
);
</script>

<template>
  <ul v-if="items.length > 0" class="stage-timings">
    <li v-for="item in items" :key="item.stage" class="stage-timings__item">
      <span class="stage-timings__label">{{ item.label }}</span>
      <span class="stage-timings__value">{{ item.value }}</span>
      <span v-if="item.runs" class="stage-timings__runs">
        {{ t('kbDocuments.detail.runs', { n: item.runs }) }}
      </span>
    </li>
  </ul>
</template>

<style scoped lang="scss">
.stage-timings {
  display: flex;
  flex-wrap: wrap;
  gap: 4px 16px;
  padding: 0;
  margin: 0;
  list-style: none;

  &__item {
    display: inline-flex;
    gap: 4px;
    align-items: baseline;
    font-size: 13px;
  }

  &__label {
    color: var(--ap-text-secondary);
  }

  &__value {
    font-variant-numeric: tabular-nums;
    color: var(--ap-text-primary);
  }

  &__runs {
    color: var(--el-color-warning);
  }
}
</style>
