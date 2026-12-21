<script setup lang="ts">
import { ElButton, ElInput, ElMessage, vLoading } from 'element-plus';
import { computed, ref, shallowRef } from 'vue';
import { useI18n } from 'vue-i18n';
import {
  createEvalCase,
  EVAL_CASE_PARAGRAPHS_MAX,
  hitTest,
  type HitOut,
  type HitTestOut,
  QUERY_MAX_LENGTH,
} from '@/api/knowledgeRetrieval';
import { showProblem } from '@/api/problem';
import { useLatestLoad } from '@/composables/useLatestLoad';
import { kbAllows, type KnowledgeTabProps } from '../tabs';
import HitResults from './HitResults.vue';
import HitTestParams from './HitTestParams.vue';
import { buildOptions, emptyOverrides } from './retrievalOptions';
import TraceDetail from './TraceDetail.vue';

/**
 * 命中测试页签（要 view）：用真实检索链路跑一次，列出命中段落和执行详情。
 * 回车执行、Shift+回车换行；有 edit 时可以勾选段落，用这次的问题建评测用例。
 */
defineOptions({ name: 'KnowledgeHitTestTab' });
const props = defineProps<KnowledgeTabProps>();
defineEmits<{ changed: [] }>();

const QUERY_MAX_ROWS = 6;
const QUERY_ROWS = { minRows: 2, maxRows: QUERY_MAX_ROWS };

interface Outcome {
  /** 这次检索用的问题：「加入评测集」用它，不用输入框里改过的 */
  query: string;
  result: HitTestOut;
}

const { t } = useI18n();
const query = ref('');
const overrides = ref(emptyOverrides());
const outcome = shallowRef<Outcome>();
const selected = ref<string[]>([]);
const adding = ref(false);
const load = useLatestLoad({ onError: showProblem });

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
      selected.value = [];
    },
  );
}

/** 回车执行；Shift+回车换行，输入法选词时的回车不算 */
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
      <div v-if="editable && selected.length > 0" class="hit-test__selection">
        <ElButton type="primary" plain :loading="adding" @click="addToEval">
          {{ t('kbRetrieval.hit.addToEval') }}
        </ElButton>
      </div>
      <HitResults
        :hits="outcome.result.results"
        :selectable="editable"
        :selected="selected"
        :limit="EVAL_CASE_PARAGRAPHS_MAX"
        @toggle="toggle"
      />
      <TraceDetail :trace="outcome.result.trace" />
    </div>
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
