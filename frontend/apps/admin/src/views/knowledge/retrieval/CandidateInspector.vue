<script setup lang="ts">
import { ElPagination } from 'element-plus';
import { computed, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import type { HitTestOut } from '@/api/knowledgeRetrieval';
import CandidateItem from './CandidateItem.vue';
import QueryTermsEditor from './QueryTermsEditor.vue';
import { candidatesAt, diagnoseCandidates, type ReverseStage } from './reverseDiagnosis';

/** 候选最多 100 条（后端 TRACE_CANDIDATES_MAX），每页这么多条 */
const PAGE_SIZE = 20;

/**
 * 候选透视：按漏斗选中的一级列出融合候选（去向、来源、各路名次与原始分、RRF 与重排分），分页显示。
 * 低于阈值的候选可一键设为重排阈值并重跑；召回一级上方是分词，有 edit 时可补同义词。
 */
defineOptions({ name: 'CandidateInspector' });

const props = defineProps<{
  kbId: string;
  outcome: HitTestOut;
  stage: ReverseStage;
  editable: boolean;
}>();

const emit = defineEmits<{
  applyThreshold: [threshold: number];
  rerun: [];
}>();

const { t } = useI18n();
const page = ref(1);

const diagnosed = computed(() => diagnoseCandidates(props.outcome));
const visible = computed(() => candidatesAt(diagnosed.value, props.stage));
const shown = computed(() =>
  visible.value.slice((page.value - 1) * PAGE_SIZE, page.value * PAGE_SIZE),
);

watch(
  () => [props.stage, props.outcome] as const,
  () => {
    page.value = 1;
  },
);
</script>

<template>
  <div class="candidate-inspector">
    <QueryTermsEditor
      v-if="stage === 'recall'"
      :kb-id="kbId"
      :trace="outcome.trace"
      :editable="editable"
      @rerun="emit('rerun')"
    />
    <template v-if="visible.length > 0">
      <ul class="candidate-inspector__list">
        <CandidateItem
          v-for="cand in shown"
          :key="cand.chunkId"
          :kb-id="kbId"
          :candidate="cand"
          @apply-threshold="emit('applyThreshold', $event)"
        />
      </ul>
      <div class="candidate-inspector__pager">
        <span>{{ t('common.total', { n: visible.length }) }}</span>
        <ElPagination
          v-model:current-page="page"
          size="small"
          layout="prev, pager, next"
          :page-size="PAGE_SIZE"
          :total="visible.length"
          hide-on-single-page
        />
      </div>
    </template>
  </div>
</template>

<style scoped lang="scss">
.candidate-inspector {
  display: flex;
  flex-direction: column;
  gap: 12px;

  &__list {
    display: flex;
    flex-direction: column;
    gap: 6px;
    max-height: 420px;
    padding: 0;
    margin: 0;
    overflow-y: auto;
    list-style: none;
  }

  &__pager {
    display: flex;
    gap: 12px;
    align-items: center;
    justify-content: flex-end;
    font-size: 13px;
    color: var(--ap-text-secondary);
  }
}
</style>
