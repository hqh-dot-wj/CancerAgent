<script setup lang="ts">
import { useI18n } from 'vue-i18n';
import type { DropStage, FunnelMetrics, OutcomeCount, ReverseStage } from './reverseDiagnosis';

/**
 * 逆向诊断漏斗：从输出往源头五级，每级写留下的数量；重排、输出两级再按淘汰原因列出淘汰的数量。
 * 选中哪一级，候选透视就按哪一级筛（v-model）。输出为空、超出预算、低于阈值时那一级描黄边。
 */
defineOptions({ name: 'ReverseDiagnosisBar' });

const props = defineProps<{
  metrics: FunnelMetrics;
}>();

const stage = defineModel<ReverseStage>({ required: true });

const STAGES: readonly ReverseStage[] = ['output', 'rerank', 'fusion', 'recall', 'source'];

const TITLE_KEYS: Readonly<Record<ReverseStage, string>> = {
  output: 'kbRetrieval.reverse.stageOutput',
  rerank: 'kbRetrieval.reverse.stageRerank',
  fusion: 'kbRetrieval.reverse.stageFusion',
  recall: 'kbRetrieval.reverse.stageRecall',
  source: 'kbRetrieval.reverse.stageSource',
};

const { t } = useI18n();

function stageMetric(item: ReverseStage): string {
  const m = props.metrics;
  if (item === 'output') {
    return `${m.outputCount} / ${m.topN}`;
  }
  if (item === 'rerank') {
    return m.rerankOn ? String(m.rerankKept) : t('kbRetrieval.trace.notReranked');
  }
  if (item === 'fusion') {
    return String(m.fusedCount);
  }
  if (item === 'recall') {
    return `${m.termCount} · ${m.routeHitsTotal}`;
  }
  return String(m.questionHitCount);
}

function dropsOf(item: ReverseStage): readonly OutcomeCount[] {
  return item === 'rerank' || item === 'output' ? props.metrics.drops[item] : [];
}

function has(item: DropStage, outcome: OutcomeCount['outcome']): boolean {
  return props.metrics.drops[item].some((drop) => drop.outcome === outcome);
}

function warns(item: ReverseStage): boolean {
  if (item === 'output') {
    return props.metrics.outputCount === 0 || has('output', 'budget_cut');
  }
  return item === 'rerank' && has('rerank', 'below_threshold');
}
</script>

<template>
  <div class="reverse-bar" role="tablist">
    <template v-for="(item, idx) in STAGES" :key="item">
      <span v-if="idx > 0" class="reverse-bar__arrow" aria-hidden="true">◀</span>
      <button
        type="button"
        role="tab"
        class="reverse-bar__node"
        :class="{ 'is-active': stage === item, 'is-warn': warns(item) }"
        :aria-selected="stage === item"
        @click="stage = item"
      >
        <span class="reverse-bar__name">{{ t(TITLE_KEYS[item]) }}</span>
        <strong class="reverse-bar__value">{{ stageMetric(item) }}</strong>
        <span v-if="dropsOf(item).length > 0" class="reverse-bar__drops">
          <span v-for="drop in dropsOf(item)" :key="drop.outcome">
            {{ t(`kbRetrieval.reverse.outcome.${drop.outcome}`) }} {{ drop.count }}
          </span>
        </span>
      </button>
    </template>
  </div>
</template>

<style scoped lang="scss">
.reverse-bar {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  align-items: center;

  &__arrow {
    font-size: 12px;
    color: var(--el-text-color-placeholder);
  }

  &__node {
    display: flex;
    flex: 1;
    flex-direction: column;
    gap: 2px;
    align-items: flex-start;
    align-self: stretch;
    min-width: 128px;
    padding: 8px 12px;
    color: inherit;
    text-align: left;
    cursor: pointer;
    background-color: var(--el-fill-color-lighter);
    border: 1px solid var(--el-border-color-light);
    border-radius: 6px;

    &.is-active {
      background-color: var(--el-color-primary-light-9);
      border-color: var(--el-color-primary);
    }

    &.is-warn {
      border-color: var(--el-color-warning);
    }
  }

  &__name {
    font-size: 12px;
    color: var(--ap-text-secondary);
  }

  &__value {
    font-size: 14px;
    font-variant-numeric: tabular-nums;
    color: var(--ap-text-primary);
  }

  &__drops {
    display: flex;
    flex-wrap: wrap;
    gap: 0 8px;
    font-size: 12px;
    font-variant-numeric: tabular-nums;
    color: var(--el-color-warning);
  }
}
</style>
