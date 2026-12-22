<script setup lang="ts">
import { ElButton, ElInput, vLoading } from 'element-plus';
import { computed, ref, shallowRef, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { EVAL_CASE_PARAGRAPHS_MAX, hitTest, QUERY_MAX_LENGTH } from '@/api/knowledgeRetrieval';
import { showProblem } from '@/api/problem';
import { useLatestLoad } from '@/composables/useLatestLoad';
import ParagraphEditDialog from '../documents/ParagraphEditDialog.vue';
import { kbAllows, type KnowledgeTabProps, useDiagnoseBridge } from '../tabs';
import BindQuestionDialog from './BindQuestionDialog.vue';
import HitResults from './HitResults.vue';
import HitTestParams from './HitTestParams.vue';
import ReverseDiagnosisPanel from './ReverseDiagnosisPanel.vue';
import { buildOptions, emptyOverrides } from './retrievalOptions';
import TraceDetail from './TraceDetail.vue';
import { type HitOutcome, useHitTestActions } from './useHitTestActions';

/**
 * 命中测试与逆向诊断手术台（要 view）：
 * 用真实检索链路跑一次，渲染五级逆向诊断漏斗、命中段落和执行详情；
 * 有 edit 时支持原地调阈值固化、补同义词、反向绑定问法、段落在线纠偏、记入待优化池和加入评测集。
 * 各动作的处理在 useHitTestActions.ts。
 */
defineOptions({ name: 'KnowledgeHitTestTab' });
const props = defineProps<KnowledgeTabProps>();
const emit = defineEmits<{ changed: [] }>();

const QUERY_MAX_ROWS = 6;
const QUERY_ROWS = { minRows: 2, maxRows: QUERY_MAX_ROWS };

const { t } = useI18n();
const query = ref('');
const overrides = ref(emptyOverrides());
const outcome = shallowRef<HitOutcome>();
const load = useLatestLoad({ onError: showProblem });
const diagnoseBridge = useDiagnoseBridge();

const editable = computed(() => kbAllows(props.kb, 'edit'));
const trimmed = computed(() => query.value.trim());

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
    },
  );
}

const {
  selected,
  adding,
  toggle,
  addToEval,
  savingDefaults,
  hasNumericOverride,
  applyThreshold,
  saveDefaults,
  bindOpen,
  bindPreset,
  openBindFromPanel,
  openBindFromCard,
  editOpen,
  editingDocId,
  editingParagraph,
  openEditFromCard,
  onParagraphSaved,
  recordMissed,
} = useHitTestActions(
  { kb: () => props.kb, outcome, search, changed: () => emit('changed') },
  overrides,
);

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
      <TraceDetail :trace="outcome.result.trace" :defaults="kb.retrieval_defaults" />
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
      v-model="editOpen"
      :kb-id="kb.id"
      :document-id="editingDocId"
      :paragraph="editingParagraph"
      @saved="onParagraphSaved"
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
