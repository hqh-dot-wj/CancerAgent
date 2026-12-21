<script setup lang="ts">
import { Delete, Plus } from '@element-plus/icons-vue';
import { ElButton, ElDialog, ElForm, ElFormItem, ElInput, ElMessage } from 'element-plus';
import { computed, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import { type DocumentOut, type FaqItemIn, importFaq } from '@/api/knowledgeDocuments';
import { showProblem } from '@/api/problem';

interface FaqDraftRow {
  id: number;
  category: string;
  question: string;
  similar: string;
  answer: string;
}

const TAG_SEPARATORS = /[,，、]+/u;
const ANSWER_ROWS = 3;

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
  return { id: nextRowId, category: '', question: '', similar: '', answer: '' };
}

const docName = ref('FAQ');
const tagsText = ref('');
const rows = ref<FaqDraftRow[]>([emptyRow()]);
const submitting = ref(false);

function splitList(raw: string): string[] {
  return [
    ...new Set(
      raw
        .split(TAG_SEPARATORS)
        .map((item) => item.trim())
        .filter(Boolean),
    ),
  ];
}

const validItems = computed<FaqItemIn[]>(() =>
  rows.value
    .filter((row) => row.question.trim() !== '' && row.answer.trim() !== '')
    .map((row) => ({
      category: row.category.trim() || null,
      question: row.question.trim(),
      answer: row.answer.trim(),
      similar_questions: splitList(row.similar),
    })),
);

const canSubmit = computed(() => docName.value.trim() !== '' && validItems.value.length > 0);

function addRow(): void {
  rows.value.push(emptyRow());
}

function removeRow(id: number): void {
  if (rows.value.length > 1) {
    rows.value = rows.value.filter((row) => row.id !== id);
  }
}

function reset(): void {
  docName.value = 'FAQ';
  tagsText.value = '';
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
      tags: splitList(tagsText.value),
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
          <ElInput v-model="docName" name="faq_name" />
        </ElFormItem>
        <ElFormItem :label="t('kbDocuments.fields.tags')">
          <ElInput
            v-model="tagsText"
            name="faq_tags"
            :placeholder="t('kbDocuments.detail.tagsPlaceholder')"
          />
        </ElFormItem>
      </div>
      <div class="faq-dialog__list">
        <div v-for="row in rows" :key="row.id" class="faq-dialog__item">
          <div class="faq-dialog__row-top">
            <ElInput
              v-model="row.category"
              :placeholder="t('kbDocuments.faqDialog.category')"
              class="faq-dialog__category"
            />
            <ElInput
              v-model="row.question"
              name="faq_question"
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
          <ElInput v-model="row.similar" :placeholder="t('kbDocuments.faqDialog.similar')" />
          <ElInput
            v-model="row.answer"
            name="faq_answer"
            type="textarea"
            :rows="ANSWER_ROWS"
            :placeholder="t('kbDocuments.faqDialog.answer')"
          />
        </div>
      </div>
      <ElButton class="faq-dialog__add" :icon="Plus" plain @click="addRow">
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
