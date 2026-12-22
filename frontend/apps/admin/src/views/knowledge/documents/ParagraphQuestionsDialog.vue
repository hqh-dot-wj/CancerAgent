<script setup lang="ts">
import { Delete } from '@element-plus/icons-vue';
import { ElButton, ElDialog, ElInput, ElMessage, vLoading } from 'element-plus';
import { computed, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import type { ParagraphOut } from '@/api/knowledgeDocuments';
import {
  addParagraphQuestions,
  deleteParagraphQuestion,
  generateParagraphQuestions,
  listParagraphQuestions,
  PARAGRAPH_QUESTION_MAX_LENGTH,
  type ParagraphQuestionOut,
  type ParagraphRef,
} from '@/api/knowledgeParagraphs';
import { showProblem } from '@/api/problem';
import EmptyState from '@/components/common/EmptyState.vue';
import ModelTargetSelect from '@/components/model/ModelTargetSelect.vue';
import { MAX_QUESTIONS_PER_BATCH } from '../limits';

const INPUT_ROWS = 3;
const DEFAULT_GENERATE_COUNT = 3;
const LINE_SPLIT = /[\r\n]+/u;

defineOptions({ name: 'ParagraphQuestionsDialog' });

const props = defineProps<{
  kbId: string;
  documentId: string;
  paragraph: ParagraphOut | null;
}>();

const visible = defineModel<boolean>({ required: true });

const emit = defineEmits<{
  changed: [];
}>();

const { t } = useI18n();
const items = ref<ParagraphQuestionOut[]>([]);
const loading = ref(false);
const draft = ref('');
const adding = ref(false);
const generating = ref(false);
const modelOrRoute = ref<string | null>(null);

const targetRef = computed<ParagraphRef | null>(() =>
  props.paragraph
    ? { kbId: props.kbId, documentId: props.documentId, paragraphId: props.paragraph.id }
    : null,
);

const draftQuestions = computed(() => [
  ...new Set(
    draft.value
      .split(LINE_SPLIT)
      .map((line) => line.trim())
      .filter(Boolean),
  ),
]);

const draftError = computed(() => {
  if (draftQuestions.value.length > MAX_QUESTIONS_PER_BATCH) {
    return t('kbDocuments.detail.questionsTooMany', { max: MAX_QUESTIONS_PER_BATCH });
  }
  const tooLong = draftQuestions.value.some((item) => item.length > PARAGRAPH_QUESTION_MAX_LENGTH);
  return tooLong
    ? t('kbDocuments.detail.questionTooLong', { max: PARAGRAPH_QUESTION_MAX_LENGTH })
    : '';
});

const canAdd = computed(() => draftQuestions.value.length > 0 && draftError.value === '');

/** 后端把已有的问法跳过，只返回新加的；一条都没加时提示「已存在」，不算成功 */
function notifySaved(saved: number, submitted: number): void {
  if (saved === 0) {
    ElMessage.info(t('kbDocuments.toast.questionsExist'));
    return;
  }
  const skipped = submitted - saved;
  ElMessage.success(
    skipped > 0
      ? t('kbDocuments.toast.questionsAddedSkipped', { n: saved, skipped })
      : t('kbDocuments.toast.questionsAdded', { n: saved }),
  );
}

async function reload(): Promise<void> {
  const current = targetRef.value;
  if (!current) {
    return;
  }
  loading.value = true;
  try {
    items.value = await listParagraphQuestions(current);
  } catch (error) {
    showProblem(error);
  } finally {
    loading.value = false;
  }
}

watch(
  () => [visible.value, props.paragraph?.id] as const,
  ([open]) => {
    if (open) {
      draft.value = '';
      void reload();
    }
  },
  { immediate: true },
);

async function submitManual(): Promise<void> {
  const current = targetRef.value;
  if (!current || !canAdd.value || adding.value) {
    return;
  }
  const batch = draftQuestions.value;
  adding.value = true;
  try {
    const saved = await addParagraphQuestions(current, batch);
    draft.value = '';
    notifySaved(saved.length, batch.length);
    if (saved.length > 0) {
      await reload();
      emit('changed');
    }
  } catch (error) {
    showProblem(error);
  } finally {
    adding.value = false;
  }
}

async function generateWithAi(): Promise<void> {
  const current = targetRef.value;
  if (!current || !modelOrRoute.value || generating.value) {
    return;
  }
  generating.value = true;
  try {
    const result = await generateParagraphQuestions(current, {
      count: DEFAULT_GENERATE_COUNT,
      model_or_route: modelOrRoute.value,
      save: true,
    });
    const saved = result.saved ?? [];
    if (result.questions.length === 0) {
      ElMessage.info(t('kbDocuments.toast.questionsNoneGenerated'));
      return;
    }
    notifySaved(saved.length, result.questions.length);
    if (saved.length > 0) {
      await reload();
      emit('changed');
    }
  } catch (error) {
    showProblem(error);
  } finally {
    generating.value = false;
  }
}

async function removeQuestion(questionId: string): Promise<void> {
  const current = targetRef.value;
  if (!current) {
    return;
  }
  try {
    await deleteParagraphQuestion(current, questionId);
    items.value = items.value.filter((item) => item.id !== questionId);
    emit('changed');
  } catch (error) {
    showProblem(error);
  }
}
</script>

<template>
  <ElDialog
    v-model="visible"
    :title="t('kbDocuments.actions.questions')"
    width="560px"
    append-to-body
    :close-on-click-modal="false"
  >
    <div v-loading="loading" class="paragraph-questions">
      <div class="paragraph-questions__ai">
        <ModelTargetSelect
          v-model="modelOrRoute"
          category="llm"
          :placeholder="t('kbDocuments.detail.generateModel')"
          :aria-label="t('kbDocuments.detail.generateModel')"
        />
        <ElButton
          type="primary"
          plain
          :disabled="!modelOrRoute"
          :loading="generating"
          @click="generateWithAi"
        >
          {{ t('kbDocuments.detail.aiGenerate') }}
        </ElButton>
      </div>
      <div class="paragraph-questions__add">
        <div class="paragraph-questions__draft">
          <ElInput
            v-model="draft"
            name="paragraph_questions"
            type="textarea"
            :rows="INPUT_ROWS"
            :placeholder="t('kbDocuments.detail.questionPlaceholder')"
            :aria-label="t('kbDocuments.detail.questionPlaceholder')"
          />
          <p v-if="draftError" class="paragraph-questions__error">{{ draftError }}</p>
        </div>
        <ElButton type="primary" :disabled="!canAdd" :loading="adding" @click="submitManual">
          {{ t('kbDocuments.detail.addQuestions') }}
        </ElButton>
      </div>
      <EmptyState
        v-if="items.length === 0 && !loading"
        :text="t('kbDocuments.detail.questionsEmpty')"
      />
      <ul v-else class="paragraph-questions__list">
        <li v-for="item in items" :key="item.id" class="paragraph-questions__row">
          <span>{{ item.question }}</span>
          <ElButton
            link
            type="danger"
            :icon="Delete"
            :aria-label="t('kbDocuments.actions.delete')"
            @click="removeQuestion(item.id)"
          />
        </li>
      </ul>
    </div>
  </ElDialog>
</template>

<style scoped lang="scss">
.paragraph-questions {
  display: flex;
  flex-direction: column;
  gap: 12px;

  &__ai {
    display: flex;
    gap: 8px;
    align-items: center;

    :deep(.el-select) {
      flex: 1;
    }
  }

  &__add {
    display: flex;
    gap: 8px;
    align-items: flex-start;
  }

  &__draft {
    display: flex;
    flex: 1;
    flex-direction: column;
    gap: 4px;
  }

  &__error {
    margin: 0;
    font-size: 12px;
    line-height: 1.5;
    color: var(--el-color-danger);
  }

  &__list {
    display: flex;
    flex-direction: column;
    gap: 6px;
    max-height: 240px;
    padding: 0;
    margin: 0;
    overflow-y: auto;
    list-style: none;
  }

  &__row {
    display: flex;
    gap: 8px;
    align-items: center;
    justify-content: space-between;
    padding: 6px 10px;
    font-size: 13px;
    border: 1px solid var(--el-border-color-lighter);
    border-radius: 4px;
  }
}
</style>
