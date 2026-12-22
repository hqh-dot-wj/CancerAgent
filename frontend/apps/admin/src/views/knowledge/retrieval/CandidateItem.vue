<script setup lang="ts">
import { ElButton, ElTag, vLoading } from 'element-plus';
import { computed, ref, shallowRef } from 'vue';
import { useI18n } from 'vue-i18n';
import type { ParagraphOut } from '@/api/knowledgeDocuments';
import { getParagraph } from '@/api/knowledgeParagraphs';
import { showProblem } from '@/api/problem';
import StatusTag from '@/components/common/StatusTag.vue';
import { useLatestLoad } from '@/composables/useLatestLoad';
import { OUTCOME_TONE, type RoutePart, routeParts } from './candidateFormat';
import { routeLabel } from './hitFormat';
import type { DiagnosedCandidate } from './reverseDiagnosis';

const RRF_DIGITS = 4;
const RERANK_DIGITS = 3;
const TITLE_SEPARATOR = ' / ';

/**
 * 候选透视里的一条候选：去向、来源、文档与标题路径；各路名次与原始分、RRF、重排分、token 数；摘要。
 * 展开时按段落 id 取一次全文；低于阈值的可以把它的重排分设为阈值并重跑。
 */
defineOptions({ name: 'CandidateItem' });

const props = defineProps<{
  kbId: string;
  candidate: DiagnosedCandidate;
}>();

const emit = defineEmits<{
  applyThreshold: [threshold: number];
}>();

const { t } = useI18n();
const expanded = ref(false);
const paragraph = shallowRef<ParagraphOut>();
const load = useLatestLoad({ onError: showProblem });

const routes = computed(() => routeParts(props.candidate.ranks, props.candidate.routeScores));
const titlePath = computed(() => props.candidate.titlePath.join(TITLE_SEPARATOR));
const canApply = computed(
  () =>
    props.candidate.outcome === 'below_threshold' && props.candidate.suggestedThreshold !== null,
);

/** 如「关键词 #2 0.1200」「向量 #4 距离 0.204」「关键词 · 子查询 2 #1 0.0800」 */
function routeText(part: RoutePart): string {
  const words = [routeLabel(part.route, t)];
  if (part.rank !== null) {
    words.push(`#${part.rank}`);
  }
  if (part.score !== null) {
    words.push(
      part.kind === 'vector' ? `${t('kbRetrieval.hit.scores.distance')} ${part.score}` : part.score,
    );
  }
  return words.join(' ');
}

function toggle(): void {
  expanded.value = !expanded.value;
  const { documentId, paragraphId } = props.candidate;
  if (!expanded.value || paragraph.value || !documentId) {
    return;
  }
  void load.run(
    (signal) => getParagraph({ kbId: props.kbId, documentId, paragraphId }, signal),
    (found) => {
      paragraph.value = found;
    },
  );
}

function applyThreshold(): void {
  const value = props.candidate.suggestedThreshold;
  if (value !== null) {
    emit('applyThreshold', value);
  }
}
</script>

<template>
  <li class="candidate-item">
    <div class="candidate-item__top">
      <StatusTag
        :tone="OUTCOME_TONE[candidate.outcome]"
        :label="t(`kbRetrieval.reverse.outcome.${candidate.outcome}`)"
      />
      <ElTag size="small" :type="candidate.sourceKind === 'question' ? 'success' : 'info'">
        {{ t(`kbRetrieval.reverse.sourceKind.${candidate.sourceKind}`) }}
      </ElTag>
      <span v-if="candidate.documentName" class="candidate-item__doc">
        {{ candidate.documentName }}<template v-if="titlePath"> · {{ titlePath }}</template>
      </span>
      <span class="candidate-item__actions">
        <ElButton v-if="canApply" link type="primary" size="small" @click="applyThreshold">
          {{ t('kbRetrieval.reverse.applyThreshold') }} ({{ candidate.suggestedThreshold }})
        </ElButton>
        <ElButton v-if="candidate.documentId" link type="primary" size="small" @click="toggle">
          {{ expanded ? t('kbRetrieval.hit.collapse') : t('kbRetrieval.hit.expand') }}
        </ElButton>
      </span>
    </div>
    <div class="candidate-item__scores">
      <span v-for="part in routes" :key="part.route">{{ routeText(part) }}</span>
      <span>RRF {{ candidate.rrf.toFixed(RRF_DIGITS) }}</span>
      <span v-if="candidate.rerank !== null">
        {{ t('kbRetrieval.hit.scores.rerank') }} {{ candidate.rerank.toFixed(RERANK_DIGITS) }}
      </span>
      <span v-if="candidate.tokenCount > 0">
        {{ t('kbRetrieval.hit.tokens', { n: candidate.tokenCount }) }}
      </span>
    </div>
    <p v-if="expanded" v-loading="load.loading" class="candidate-item__full">
      {{ paragraph?.content ?? candidate.contentPreview }}
    </p>
    <p v-else-if="candidate.contentPreview" class="candidate-item__preview">
      {{ candidate.contentPreview }}
    </p>
  </li>
</template>

<style scoped lang="scss">
.candidate-item {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 8px 10px;
  border: 1px solid var(--el-border-color-extra-light);
  border-radius: 6px;

  &__top {
    display: flex;
    flex-wrap: wrap;
    gap: 8px;
    align-items: center;
    font-size: 12px;
  }

  &__doc {
    min-width: 0;
    font-weight: 500;
    color: var(--ap-text-primary);
    overflow-wrap: anywhere;
  }

  &__actions {
    display: inline-flex;
    gap: 8px;
    margin-left: auto;

    :deep(.el-button + .el-button) {
      margin-left: 0;
    }
  }

  &__scores {
    display: flex;
    flex-wrap: wrap;
    gap: 4px 12px;
    font-size: 12px;
    font-variant-numeric: tabular-nums;
    color: var(--ap-text-secondary);
  }

  &__preview,
  &__full {
    margin: 0;
    font-size: 12px;
    line-height: 1.5;
    color: var(--ap-text-secondary);
  }

  &__full {
    min-height: 24px;
    color: var(--ap-text-primary);
    white-space: pre-wrap;
  }
}
</style>
