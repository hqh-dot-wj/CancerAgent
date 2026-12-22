<script setup lang="ts">
import { Delete, Plus } from '@element-plus/icons-vue';
import { ElButton, ElDialog, ElForm, ElFormItem, ElInput, ElMessage } from 'element-plus';
import { computed, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import { type DocumentOut, type FaqItemIn, importFaq } from '@/api/knowledgeDocuments';
import { PARAGRAPH_QUESTION_MAX_LENGTH } from '@/api/knowledgeParagraphs';
import { showProblem } from '@/api/problem';
import {
  CATEGORY_MAX_LENGTH,
  DOCUMENT_TAG_MAX_LENGTH,
  DOCUMENT_TAGS_MAX,
  FAQ_ITEMS_MAX,
  FILENAME_MAX_LENGTH,
  MAX_PARAGRAPH_CHARS,
  SIMILAR_QUESTIONS_MAX,
} from '../limits';
import TagListInput from '@/components/common/TagListInput.vue';
import { appendRows, type FaqDraft } from './faqTable';
import FaqPasteImport from './FaqPasteImport.vue';

interface FaqDraftRow {
  id: number;
  category: string;
  question: string;
  similar: string[];
  answer: string;
}

const ANSWER_ROWS = 3;

/**
 * 导入问答：粘贴表格或选 CSV 文件解析成下面的预览表（FaqPasteImport），也可以逐条添加；
 * 每行可改可删，最多 FAQ_ITEMS_MAX 条，超出的丢掉并提示。问题、答案都填了的行才会提交。
 */
defineOptions({ name: 'FaqImportDialog' });

const props = defineProps<{
  kbId: string;
}>();

const visible = defineModel<boolean>({ required: true });

const emit = defineEmits<{
  imported: [document: DocumentOut];
}>();

const { t } = useI18n();
let nextRowId = 1;

function emptyRow(): FaqDraftRow {
  nextRowId += 1;
  return { id: nextRowId, category: '', question: '', similar: [], answer: '' };
}

const docName = ref('FAQ');
const tags = ref<string[]>([]);
const rows = ref<FaqDraftRow[]>([emptyRow()]);
const submitting = ref(false);

const validItems = computed<FaqItemIn[]>(() =>
  rows.value
    .filter((row) => row.question.trim() !== '' && row.answer.trim() !== '')
    .map((row) => ({
      category: row.category.trim() || null,
      question: row.question.trim(),
      answer: row.answer.trim(),
      similar_questions: [...row.similar],
    })),
);

const canSubmit = computed(() => docName.value.trim() !== '' && validItems.value.length > 0);
const rowsFull = computed(() => rows.value.length >= FAQ_ITEMS_MAX);

function addRow(): void {
  if (!rowsFull.value) {
    rows.value.push(emptyRow());
  }
}

function isBlank(row: FaqDraftRow): boolean {
  const filled = [row.category, row.question, row.answer].some((value) => value.trim() !== '');
  return !filled && row.similar.length === 0;
}

function onParsed(drafts: FaqDraft[]): void {
  const incoming = drafts.map((draft) => ({ ...emptyRow(), ...draft }));
  const merged = appendRows(rows.value, incoming, { isBlank, max: FAQ_ITEMS_MAX });
  rows.value = merged.rows.length > 0 ? merged.rows : [emptyRow()];
  if (merged.truncated) {
    ElMessage.warning(t('kbDocuments.faqDialog.truncated', { max: FAQ_ITEMS_MAX }));
  }
}

function removeRow(id: number): void {
  if (rows.value.length > 1) {
    rows.value = rows.value.filter((row) => row.id !== id);
  }
}

function reset(): void {
  docName.value = 'FAQ';
  tags.value = [];
  rows.value = [emptyRow()];
}

async function submit(): Promise<void> {
  if (!canSubmit.value || submitting.value) {
    return;
  }
  submitting.value = true;
  try {
    const created = await importFaq(props.kbId, {
      name: docName.value.trim(),
      tags: [...tags.value],
      items: validItems.value,
    });
    ElMessage.success(t('kbDocuments.toast.queued'));
    visible.value = false;
    emit('imported', created);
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
    :title="t('kbDocuments.faqDialog.title')"
    width="680px"
    append-to-body
    :close-on-click-modal="false"
    @closed="reset"
  >
    <ElForm label-position="top" @submit.prevent="submit">
      <div class="faq-dialog__meta">
        <ElFormItem :label="t('kbDocuments.faqDialog.docName')" required>
          <ElInput v-model="docName" name="faq_name" :maxlength="FILENAME_MAX_LENGTH" />
        </ElFormItem>
        <ElFormItem :label="t('kbDocuments.fields.tags')">
          <TagListInput
            v-model="tags"
            name="faq_tags"
            :max="DOCUMENT_TAGS_MAX"
            :max-length="DOCUMENT_TAG_MAX_LENGTH"
            :placeholder="t('kbDocuments.fields.tags')"
          />
        </ElFormItem>
      </div>
      <FaqPasteImport @parsed="onParsed" />
      <div class="faq-dialog__list">
        <div v-for="row in rows" :key="row.id" class="faq-dialog__item">
          <div class="faq-dialog__row-top">
            <ElInput
              v-model="row.category"
              :maxlength="CATEGORY_MAX_LENGTH"
              :placeholder="t('kbDocuments.faqDialog.category')"
              class="faq-dialog__category"
            />
            <ElInput
              v-model="row.question"
              name="faq_question"
              :maxlength="PARAGRAPH_QUESTION_MAX_LENGTH"
              :placeholder="t('kbDocuments.faqDialog.question')"
            />
            <ElButton
              v-if="rows.length > 1"
              link
              type="danger"
              :icon="Delete"
              :aria-label="t('kbDocuments.actions.remove')"
              @click="removeRow(row.id)"
            />
          </div>
          <TagListInput
            v-model="row.similar"
            name="faq_similar"
            :max="SIMILAR_QUESTIONS_MAX"
            :max-length="PARAGRAPH_QUESTION_MAX_LENGTH"
            :placeholder="t('kbDocuments.faqDialog.similar')"
          />
          <ElInput
            v-model="row.answer"
            name="faq_answer"
            type="textarea"
            :rows="ANSWER_ROWS"
            :maxlength="MAX_PARAGRAPH_CHARS"
            :placeholder="t('kbDocuments.faqDialog.answer')"
          />
        </div>
      </div>
      <ElButton class="faq-dialog__add" :icon="Plus" plain :disabled="rowsFull" @click="addRow">
        {{ t('kbDocuments.faqDialog.addRow') }}
      </ElButton>
    </ElForm>
    <template #footer>
      <ElButton @click="visible = false">{{ t('common.cancel') }}</ElButton>
      <ElButton type="primary" :loading="submitting" :disabled="!canSubmit" @click="submit">
        {{ t('kbDocuments.faqDialog.submit') }}
      </ElButton>
    </template>
  </ElDialog>
</template>

<style scoped lang="scss">
.faq-dialog {
  &__meta {
    display: grid;
    grid-template-columns: 1fr 1fr;
    gap: 12px;
  }

  &__list {
    display: flex;
    flex-direction: column;
    gap: 12px;
    max-height: 360px;
    padding-right: 4px;
    overflow-y: auto;
  }

  &__item {
    display: flex;
    flex-direction: column;
    gap: 8px;
    padding: 12px;
    border: 1px solid var(--el-border-color-lighter);
    border-radius: 6px;
  }

  &__row-top {
    display: flex;
    gap: 8px;
    align-items: center;
  }

  &__category {
    flex-shrink: 0;
    width: 150px;
  }

  &__add {
    margin-top: 12px;
  }
}
</style>
