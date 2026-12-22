<script setup lang="ts">
import { ElButton, ElDialog, ElForm, ElFormItem, ElInput, ElMessage, vLoading } from 'element-plus';
import { computed, ref, shallowRef, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { addParagraphQuestions, PARAGRAPH_QUESTION_MAX_LENGTH } from '@/api/knowledgeParagraphs';
import { hitTest, type HitOut } from '@/api/knowledgeRetrieval';
import { showProblem } from '@/api/problem';
import { useLatestLoad } from '@/composables/useLatestLoad';
import HitResults from './HitResults.vue';

const SINGLE_LIMIT = 1;

/**
 * 把问法绑到一个段落上，作为它的关联问题。从命中卡片进来时目标段落已定；
 * 从诊断面板进来时用问题或关键词跑一次不重排的命中测试，单选一个段落。
 * 后端跳过已有的问法、只返回新加的：返回空时提示「已存在」，不算成功。
 */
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
      // 命中测试的问题最长 500 字，关联问法最长 300 字
      question.value = initial.slice(0, PARAGRAPH_QUESTION_MAX_LENGTH);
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
    const saved = await addParagraphQuestions(
      { kbId: props.kbId, documentId: dest.documentId, paragraphId: dest.paragraphId },
      [question.value.trim()],
    );
    visible.value = false;
    if (saved.length === 0) {
      ElMessage.info(t('kbRetrieval.hit.questionExists'));
      return;
    }
    ElMessage.success(t('kbRetrieval.hit.boundQuestion'));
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
        <ElInput
          v-model="question"
          name="bind_question"
          :maxlength="PARAGRAPH_QUESTION_MAX_LENGTH"
          show-word-limit
        />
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
