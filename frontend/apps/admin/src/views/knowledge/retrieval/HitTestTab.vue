<script setup lang="ts">
import { ElButton, ElInput, ElMessage, vLoading } from 'element-plus';
import { computed, ref, shallowRef, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { updateKnowledgeBase } from '@/api/knowledge';
import type { ParagraphOut } from '@/api/knowledgeDocuments';
import {
  createEvalCase,
  EVAL_CASE_PARAGRAPHS_MAX,
  type HitOut,
  hitTest,
  type HitTestOut,
  QUERY_MAX_LENGTH,
  recordMissedQuery,
} from '@/api/knowledgeRetrieval';
import { showProblem } from '@/api/problem';
import { useLatestLoad } from '@/composables/useLatestLoad';
import ParagraphEditDialog from '../documents/ParagraphEditDialog.vue';
import { kbAllows, type KnowledgeTabProps, useDiagnoseBridge } from '../tabs';
import BindQuestionDialog from './BindQuestionDialog.vue';
import HitResults from './HitResults.vue';
import HitTestParams from './HitTestParams.vue';
import ReverseDiagnosisPanel from './ReverseDiagnosisPanel.vue';
import { buildOptions, emptyOverrides, mergeIntoDefaults, PARAM_SPECS } from './retrievalOptions';
import TraceDetail from './TraceDetail.vue';

/**
 * 命中测试与逆向诊断手术台（要 view）：
 * 用真实检索链路跑一次，渲染五级逆向诊断漏斗、命中段落和执行详情；
 * 有 edit 时支持原地调阈值固化、补同义词、反向绑定问法、段落在线纠偏、记入待优化池和加入评测集。
 */
defineOptions({ name: 'KnowledgeHitTestTab' });
const props = defineProps<KnowledgeTabProps>();
const emit = defineEmits<{ changed: [] }>();

const QUERY_MAX_ROWS = 6;
const QUERY_ROWS = { minRows: 2, maxRows: QUERY_MAX_ROWS };

interface Outcome {
  query: string;
  result: HitTestOut;
}

const { t } = useI18n();
const query = ref('');
const overrides = ref(emptyOverrides());
const outcome = shallowRef<Outcome>();
const selected = ref<string[]>([]);
const adding = ref(false);
const savingDefaults = ref(false);
const bindOpen = ref(false);
const bindPreset = ref<{ documentId: string; paragraphId: string } | null>(null);
const editParagraphOpen = ref(false);
const editingDocId = ref('');
const editingParagraph = ref<ParagraphOut | null>(null);
const load = useLatestLoad({ onError: showProblem });
const diagnoseBridge = useDiagnoseBridge();

const editable = computed(() => kbAllows(props.kb, 'edit'));
const trimmed = computed(() => query.value.trim());
const hasNumericOverride = computed(() =>
  PARAM_SPECS.some((spec) => overrides.value[spec.key] !== null),
);

function search(): Promise<void> {
  const text = trimmed.value;
  if (!text) {
    return Promise.resolve();
  }
  const body = { query: text, options: buildOptions(overrides.value) };
  return load.run(
    (signal) => hitTest(props.kb.id, body, signal),
    (result) => {
      outcome.value = { query: text, result };
      selected.value = [];
    },
  );
}

if (diagnoseBridge) {
  watch(
    diagnoseBridge.pendingQuery,
    (incoming) => {
      if (incoming) {
        query.value = incoming;
        diagnoseBridge.pendingQuery.value = null;
        void search();
      }
    },
    { immediate: true },
  );
}

function onEnter(event: Event): void {
  const key = event as KeyboardEvent;
  if (key.shiftKey || key.isComposing) {
    return;
  }
  event.preventDefault();
  void search();
}

function toggle(hit: HitOut, checked: boolean): void {
  const rest = selected.value.filter((id) => id !== hit.paragraph_id);
  selected.value = checked ? [...rest, hit.paragraph_id] : rest;
}

async function addToEval(): Promise<void> {
  const current = outcome.value;
  if (!current || selected.value.length === 0) {
    return;
  }
  adding.value = true;
  try {
    await createEvalCase(props.kb.id, {
      question: current.query,
      expected_paragraph_ids: selected.value,
    });
    selected.value = [];
    ElMessage.success(t('kbRetrieval.hit.added'));
  } catch (error) {
    showProblem(error);
  } finally {
    adding.value = false;
  }
}

function applyThreshold(threshold: number): void {
  overrides.value = { ...overrides.value, rerank: true, rerank_threshold: threshold };
  void search();
}

async function saveDefaults(): Promise<void> {
  if (savingDefaults.value) {
    return;
  }
  savingDefaults.value = true;
  try {
    await updateKnowledgeBase(props.kb.id, {
      retrieval_defaults: mergeIntoDefaults(props.kb.retrieval_defaults, overrides.value),
    });
    ElMessage.success(t('kbRetrieval.reverse.savedKbDefault'));
    emit('changed');
  } catch (error) {
    showProblem(error);
  } finally {
    savingDefaults.value = false;
  }
}

function openBindFromPanel(): void {
  bindPreset.value = null;
  bindOpen.value = true;
}

function openBindFromCard(hit: HitOut): void {
  bindPreset.value = { documentId: hit.document_id, paragraphId: hit.paragraph_id };
  bindOpen.value = true;
}

function openEditFromCard(hit: HitOut): void {
  editingDocId.value = hit.document_id;
  editingParagraph.value = {
    id: hit.paragraph_id,
    position: 0,
    title_path: hit.title_path,
    content: hit.content,
    page_start: hit.page_start ?? null,
    page_end: hit.page_end ?? null,
    token_count: 0,
    enabled: true,
    question_count: hit.matched_questions?.length ?? 0,
  };
  editParagraphOpen.value = true;
}

async function recordMissed(): Promise<void> {
  const current = outcome.value;
  if (!current) {
    return;
  }
  const topHit = current.result.results[0];
  const topScore = topHit ? (topHit.scores.rerank ?? topHit.scores.rrf) : null;
  try {
    await recordMissedQuery(props.kb.id, {
      query: current.query,
      hit_count: current.result.results.length,
      top_score: topScore,
      source: 'hit_test',
    });
    ElMessage.success(t('kbRetrieval.hit.recordedMissed'));
  } catch (error) {
    showProblem(error);
  }
}
</script>

<template>
  <div class="hit-test">
    <div class="hit-test__query">
      <ElInput
        v-model="query"
        type="textarea"
        name="query"
        :autosize="QUERY_ROWS"
        :maxlength="QUERY_MAX_LENGTH"
        show-word-limit
        :placeholder="t('kbRetrieval.query')"
        :aria-label="t('kbRetrieval.query')"
        @keydown.enter="onEnter"
      />
      <ElButton type="primary" :disabled="!trimmed" :loading="load.loading" @click="search">
        {{ t('kbRetrieval.search') }}
      </ElButton>
    </div>
    <HitTestParams v-model="overrides" :kb="kb" />
    <div v-if="outcome" v-loading="load.loading" class="hit-test__outcome">
      <ReverseDiagnosisPanel
        :kb-id="kb.id"
        :query="outcome.query"
        :outcome="outcome.result"
        :editable="editable"
        :can-save-defaults="hasNumericOverride"
        :saving-defaults="savingDefaults"
        @apply-threshold="applyThreshold"
        @save-defaults="saveDefaults"
        @open-bind-question="openBindFromPanel"
        @record-missed="recordMissed"
        @rerun="search"
      />
      <div v-if="editable && selected.length > 0" class="hit-test__selection">
        <ElButton type="primary" plain :loading="adding" @click="addToEval">
          {{ t('kbRetrieval.hit.addToEval') }}
        </ElButton>
      </div>
      <HitResults
        :hits="outcome.result.results"
        :selectable="editable"
        :editable="editable"
        :selected="selected"
        :limit="EVAL_CASE_PARAGRAPHS_MAX"
        @toggle="toggle"
        @bind-question="openBindFromCard"
        @edit-paragraph="openEditFromCard"
      />
      <TraceDetail :trace="outcome.result.trace" />
    </div>
    <BindQuestionDialog
      v-if="editable"
      v-model="bindOpen"
      :kb-id="kb.id"
      :initial-question="outcome?.query ?? trimmed"
      :preset-target="bindPreset"
      @bound="search"
    />
    <ParagraphEditDialog
      v-if="editable && editingDocId"
      v-model="editParagraphOpen"
      :kb-id="kb.id"
      :document-id="editingDocId"
      :paragraph="editingParagraph"
      @saved="search"
    />
  </div>
</template>

<style scoped lang="scss">
.hit-test {
  display: flex;
  flex-direction: column;
  gap: 16px;

  &__query {
    display: flex;
    gap: 12px;
    align-items: flex-start;
  }

  &__outcome {
    display: flex;
    flex-direction: column;
    gap: 12px;
  }

  &__selection {
    display: flex;
    justify-content: flex-end;
  }
}
</style>
