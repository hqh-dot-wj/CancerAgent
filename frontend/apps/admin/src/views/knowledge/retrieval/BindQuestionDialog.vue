<script setup lang="ts">
import { ElButton, ElDialog, ElForm, ElFormItem, ElInput, ElMessage, vLoading } from 'element-plus';
import { computed, ref, shallowRef, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { addParagraphQuestions } from '@/api/knowledgeParagraphs';
import { hitTest, type HitOut, QUERY_MAX_LENGTH } from '@/api/knowledgeRetrieval';
import { showProblem } from '@/api/problem';
import { useLatestLoad } from '@/composables/useLatestLoad';
import HitResults from './HitResults.vue';

const SINGLE_LIMIT = 1;

defineOptions({ name: 'BindQuestionDialog' });

const props = defineProps<{
  kbId: string;
  initialQuestion: string;
  /** 若从某张命中卡片直接点进来，可预先指定目标段落 */
  presetTarget?: { documentId: string; paragraphId: string } | null;
}>();

const visible = defineModel<boolean>({ required: true });

const emit = defineEmits<{
  bound: [];
}>();

const { t } = useI18n();
const question = ref('');
const keyword = ref('');
const hits = shallowRef<HitOut[]>([]);
const pickedHit = shallowRef<HitOut | null>(null);
const submitting = ref(false);
const load = useLatestLoad({ onError: showProblem });

const target = computed(() =>
  props.presetTarget
    ? props.presetTarget
    : pickedHit.value
      ? { documentId: pickedHit.value.document_id, paragraphId: pickedHit.value.paragraph_id }
      : null,
);

const selectedIds = computed(() => (target.value ? [target.value.paragraphId] : []));
const canSubmit = computed(() => question.value.trim() !== '' && target.value !== null);

watch(
  () => [visible.value, props.initialQuestion, props.presetTarget] as const,
  ([open, initial]) => {
    if (open) {
      question.value = initial;
      keyword.value = '';
      hits.value = [];
      pickedHit.value = null;
    }
  },
  { immediate: true },
);

function findParagraphs(): Promise<void> {
  const text = keyword.value.trim() || question.value.trim();
  if (!text) {
    return Promise.resolve();
  }
  return load.run(
    (signal) => hitTest(props.kbId, { query: text, options: { rerank: false } }, signal),
    (res) => {
      hits.value = res.results;
    },
  );
}

function onToggle(hit: HitOut, checked: boolean): void {
  pickedHit.value = checked ? hit : null;
}

async function submit(): Promise<void> {
  const dest = target.value;
  if (!dest || !canSubmit.value || submitting.value) {
    return;
  }
  submitting.value = true;
  try {
    await addParagraphQuestions(
      { kbId: props.kbId, documentId: dest.documentId, paragraphId: dest.paragraphId },
      [question.value.trim()],
    );
    ElMessage.success(t('kbRetrieval.hit.boundQuestion'));
    visible.value = false;
    emit('bound');
  } catch (error) {
    showProblem(error);
  } finally {
    submitting.value = false;
  }
}
</script>

<template>
  <ElDialog
    v-model="visible"
    :title="t('kbRetrieval.reverse.bindToTarget')"
    width="680px"
    append-to-body
    :close-on-click-modal="false"
  >
    <ElForm label-position="top" @submit.prevent="submit">
      <ElFormItem :label="t('kbRetrieval.query')" required>
        <ElInput v-model="question" name="bind_question" :maxlength="QUERY_MAX_LENGTH" />
      </ElFormItem>
      <div v-if="!presetTarget" class="bind-dialog__finder">
        <div class="bind-dialog__bar">
          <ElInput
            v-model="keyword"
            name="bind_keyword"
            clearable
            :placeholder="t('kbRetrieval.cases.keyword')"
            @keydown.enter.prevent="findParagraphs"
          />
          <ElButton :loading="load.loading" @click="findParagraphs">
            {{ t('kbRetrieval.cases.find') }}
          </ElButton>
        </div>
        <div v-if="hits.length > 0" v-loading="load.loading" class="bind-dialog__results">
          <HitResults
            :hits="hits"
            selectable
            :selected="selectedIds"
            :limit="SINGLE_LIMIT"
            @toggle="onToggle"
          />
        </div>
      </div>
    </ElForm>
    <template #footer>
      <ElButton @click="visible = false">{{ t('common.cancel') }}</ElButton>
      <ElButton type="primary" :loading="submitting" :disabled="!canSubmit" @click="submit">
        {{ t('kbRetrieval.cases.save') }}
      </ElButton>
    </template>
  </ElDialog>
</template>

<style scoped lang="scss">
.bind-dialog {
  &__finder {
    display: flex;
    flex-direction: column;
    gap: 12px;
  }

  &__bar {
    display: flex;
    gap: 8px;
  }

  &__results {
    max-height: 320px;
    overflow-y: auto;
  }
}
</style>
