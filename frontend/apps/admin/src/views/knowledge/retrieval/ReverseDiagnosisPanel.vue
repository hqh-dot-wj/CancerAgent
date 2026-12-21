<script setup lang="ts">
import { ElButton, ElInput, ElMessage, ElTag } from 'element-plus';
import { computed, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import { addTerms } from '@/api/knowledge';
import type { HitTestOut } from '@/api/knowledgeRetrieval';
import { showProblem } from '@/api/problem';
import StatusTag from '@/components/common/StatusTag.vue';
import {
  type CandidateVerdict,
  diagnoseCandidates,
  type DiagnosedCandidate,
  type ReverseStage,
  summarizeFunnel,
} from './reverseDiagnosis';

const RRF_DIGITS = 4;
const RERANK_DIGITS = 3;

defineOptions({ name: 'ReverseDiagnosisPanel' });

const props = defineProps<{
  kbId: string;
  query: string;
  outcome: HitTestOut;
  editable: boolean;
  canSaveDefaults: boolean;
  savingDefaults: boolean;
}>();

const emit = defineEmits<{
  applyThreshold: [threshold: number];
  saveDefaults: [];
  openBindQuestion: [];
  recordMissed: [];
  rerun: [];
}>();

const { t } = useI18n();
const activeStage = ref<ReverseStage>('rerank');
const pickedTerm = ref('');
const synonymInput = ref('');
const savingTerm = ref(false);

const diagnosed = computed(() => diagnoseCandidates(props.outcome));
const metrics = computed(() => summarizeFunnel(props.outcome, diagnosed.value));

const STAGES: readonly ReverseStage[] = ['output', 'rerank', 'fusion', 'recall', 'source'];

function stageTitle(stage: ReverseStage): string {
  const map: Record<ReverseStage, string> = {
    output: t('kbRetrieval.reverse.stageOutput'),
    rerank: t('kbRetrieval.reverse.stageRerank'),
    fusion: t('kbRetrieval.reverse.stageFusion'),
    recall: t('kbRetrieval.reverse.stageRecall'),
    source: t('kbRetrieval.reverse.stageSource'),
  };
  return map[stage];
}

function stageMetric(stage: ReverseStage): string {
  const m = metrics.value;
  if (stage === 'output') {
    return `${m.outputCount} / ${m.topN}`;
  }
  if (stage === 'rerank') {
    return m.droppedByThreshold > 0
      ? t('kbRetrieval.reverse.droppedByThreshold', { n: m.droppedByThreshold })
      : String(m.rerankedCount);
  }
  if (stage === 'fusion') {
    return String(m.fusedCount);
  }
  if (stage === 'recall') {
    return `${m.termCount} · ${m.routeHitsTotal}`;
  }
  return String(m.questionHitCount);
}

function verdictTone(verdict: CandidateVerdict): 'success' | 'danger' | 'warning' {
  if (verdict === 'kept') {
    return 'success';
  }
  return verdict === 'filtered' ? 'danger' : 'warning';
}

function formatRanks(ranks: Record<string, number>): string {
  return Object.entries(ranks)
    .map(([route, rank]) => `${route}#${rank}`)
    .join(' · ');
}

const visibleCandidates = computed<DiagnosedCandidate[]>(() => {
  if (activeStage.value === 'output') {
    return diagnosed.value.filter((item) => item.verdict === 'kept');
  }
  if (activeStage.value === 'source') {
    return diagnosed.value.filter((item) => item.sourceKind === 'question');
  }
  return diagnosed.value;
});

function pickTermForSynonym(term: string): void {
  pickedTerm.value = term;
  synonymInput.value = '';
}

async function submitSynonym(): Promise<void> {
  const head = pickedTerm.value.trim();
  const syn = synonymInput.value.trim();
  if (!head || !syn || savingTerm.value) {
    return;
  }
  savingTerm.value = true;
  try {
    await addTerms(props.kbId, [`${head} = ${syn}`]);
    ElMessage.success(t('kbBases.terms.savedSynonyms'));
    pickedTerm.value = '';
    synonymInput.value = '';
    emit('rerun');
  } catch (error) {
    showProblem(error);
  } finally {
    savingTerm.value = false;
  }
}
</script>

<template>
  <section class="reverse-panel">
    <header class="reverse-panel__head">
      <h4 class="reverse-panel__title">{{ t('kbRetrieval.reverse.title') }}</h4>
      <div class="reverse-panel__actions">
        <ElButton
          v-if="editable && canSaveDefaults"
          size="small"
          type="primary"
          plain
          :loading="savingDefaults"
          @click="emit('saveDefaults')"
        >
          {{ t('kbRetrieval.reverse.saveAsKbDefault') }}
        </ElButton>
        <ElButton v-if="editable" size="small" plain @click="emit('openBindQuestion')">
          {{ t('kbRetrieval.reverse.bindToTarget') }}
        </ElButton>
        <ElButton v-if="editable" size="small" plain @click="emit('recordMissed')">
          {{ t('kbRetrieval.hit.recordMissed') }}
        </ElButton>
      </div>
    </header>

    <div class="reverse-panel__funnel" role="tablist">
      <template v-for="(stage, idx) in STAGES" :key="stage">
        <span v-if="idx > 0" class="reverse-panel__arrow" aria-hidden="true">◀</span>
        <button
          type="button"
          role="tab"
          class="reverse-panel__node"
          :class="{
            'is-active': activeStage === stage,
            'is-warn':
              (stage === 'output' && metrics.outputCount === 0) ||
              (stage === 'rerank' && metrics.droppedByThreshold > 0),
          }"
          :aria-selected="activeStage === stage"
          @click="activeStage = stage"
        >
          <span class="reverse-panel__node-name">{{ stageTitle(stage) }}</span>
          <strong class="reverse-panel__node-val">{{ stageMetric(stage) }}</strong>
        </button>
      </template>
    </div>

    <div v-if="activeStage === 'recall'" class="reverse-panel__recall">
      <div class="reverse-panel__terms">
        <span class="reverse-panel__label">{{ t('kbRetrieval.trace.terms') }}</span>
        <ElTag
          v-for="term in outcome.trace.query_terms"
          :key="term"
          size="small"
          :type="pickedTerm === term ? 'primary' : 'info'"
          class="reverse-panel__term-tag"
          @click="editable && pickTermForSynonym(term)"
        >
          {{ term }}
          <template v-if="editable"> + {{ t('kbRetrieval.reverse.addSynonymFor') }}</template>
        </ElTag>
      </div>
      <div v-if="(outcome.trace.expanded_terms ?? []).length > 0" class="reverse-panel__terms">
        <span class="reverse-panel__label">{{ t('kbRetrieval.trace.expandedTerms') }}</span>
        <ElTag v-for="term in outcome.trace.expanded_terms" :key="term" size="small" type="success">
          {{ term }}
        </ElTag>
      </div>
      <div v-if="editable && pickedTerm" class="reverse-panel__syn-editor">
        <span class="reverse-panel__syn-head">{{ pickedTerm }} =</span>
        <ElInput
          v-model="synonymInput"
          name="reverse_synonym"
          size="small"
          :placeholder="t('kbBases.terms.synonymsPlaceholder')"
          @keydown.enter.prevent="submitSynonym"
        />
        <ElButton
          size="small"
          type="primary"
          :loading="savingTerm"
          :disabled="!synonymInput.trim()"
          @click="submitSynonym"
        >
          {{ t('kbBases.settings.save') }}
        </ElButton>
      </div>
    </div>

    <ul v-if="visibleCandidates.length > 0" class="reverse-panel__candidates">
      <li v-for="cand in visibleCandidates" :key="cand.chunkId" class="reverse-panel__cand">
        <div class="reverse-panel__cand-top">
          <StatusTag
            :tone="verdictTone(cand.verdict)"
            :label="t(`kbRetrieval.reverse.candidateStatus.${cand.verdict}`)"
          />
          <ElTag size="small" :type="cand.sourceKind === 'question' ? 'success' : 'info'">
            {{ t(`kbRetrieval.reverse.sourceKind.${cand.sourceKind}`) }}
          </ElTag>
          <span v-if="cand.documentName" class="reverse-panel__doc">{{ cand.documentName }}</span>
          <span class="reverse-panel__scores">
            <span v-if="formatRanks(cand.ranks)">{{ formatRanks(cand.ranks) }}</span>
            <span>RRF {{ cand.rrf.toFixed(RRF_DIGITS) }}</span>
            <span v-if="cand.rerank !== null">
              {{ t('kbRetrieval.hit.scores.rerank') }} {{ cand.rerank.toFixed(RERANK_DIGITS) }}
            </span>
          </span>
          <ElButton
            v-if="cand.verdict === 'filtered' && cand.suggestedThreshold !== null"
            link
            type="primary"
            size="small"
            @click="emit('applyThreshold', cand.suggestedThreshold)"
          >
            {{ t('kbRetrieval.reverse.applyThreshold') }} ({{ cand.suggestedThreshold }})
          </ElButton>
        </div>
        <p v-if="cand.contentPreview" class="reverse-panel__preview">{{ cand.contentPreview }}</p>
      </li>
    </ul>
  </section>
</template>

<style scoped lang="scss">
.reverse-panel {
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding: 14px 16px;
  background-color: var(--el-fill-color-blank);
  border: 1px solid var(--el-border-color-lighter);
  border-radius: 8px;

  &__head {
    display: flex;
    flex-wrap: wrap;
    gap: 8px;
    align-items: center;
    justify-content: space-between;
  }

  &__title {
    margin: 0;
    font-size: 14px;
    font-weight: 600;
    color: var(--ap-text-primary);
  }

  &__actions {
    display: flex;
    flex-wrap: wrap;
    gap: 8px;
  }

  &__funnel {
    display: flex;
    flex-wrap: wrap;
    gap: 6px;
    align-items: center;
  }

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

  &__node-name {
    font-size: 12px;
    color: var(--ap-text-secondary);
  }

  &__node-val {
    font-size: 14px;
    font-variant-numeric: tabular-nums;
    color: var(--ap-text-primary);
  }

  &__recall {
    display: flex;
    flex-direction: column;
    gap: 8px;
  }

  &__terms {
    display: flex;
    flex-wrap: wrap;
    gap: 6px;
    align-items: center;
  }

  &__label {
    font-size: 12px;
    color: var(--ap-text-secondary);
  }

  &__term-tag {
    cursor: pointer;
  }

  &__syn-editor {
    display: flex;
    gap: 8px;
    align-items: center;
    max-width: 480px;
  }

  &__syn-head {
    flex-shrink: 0;
    font-size: 13px;
    font-weight: 600;
  }

  &__candidates {
    display: flex;
    flex-direction: column;
    gap: 6px;
    max-height: 280px;
    padding: 0;
    margin: 0;
    overflow-y: auto;
    list-style: none;
  }

  &__cand {
    display: flex;
    flex-direction: column;
    gap: 4px;
    padding: 8px 10px;
    border: 1px solid var(--el-border-color-extra-light);
    border-radius: 6px;
  }

  &__cand-top {
    display: flex;
    flex-wrap: wrap;
    gap: 8px;
    align-items: center;
    font-size: 12px;
  }

  &__doc {
    font-weight: 500;
    color: var(--ap-text-primary);
  }

  &__scores {
    display: inline-flex;
    gap: 10px;
    margin-left: auto;
    font-variant-numeric: tabular-nums;
    color: var(--ap-text-secondary);
  }

  &__preview {
    margin: 0;
    font-size: 12px;
    line-height: 1.5;
    color: var(--ap-text-secondary);
  }
}
</style>
