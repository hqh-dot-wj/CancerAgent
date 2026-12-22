<script setup lang="ts">
import { ElButton, ElDialog, ElForm, ElFormItem, ElInput, ElMessage } from 'element-plus';
import { computed, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import type { ParagraphOut } from '@/api/knowledgeDocuments';
import { createParagraph, updateParagraph } from '@/api/knowledgeParagraphs';
import { showProblem } from '@/api/problem';
import { MAX_PARAGRAPH_CHARS, MAX_TITLE_DEPTH, MAX_TITLE_LENGTH } from '../limits';
import TagListInput from '@/components/common/TagListInput.vue';

const CONTENT_ROWS = 8;

defineOptions({ name: 'ParagraphEditDialog' });

const props = defineProps<{
  kbId: string;
  documentId: string;
  paragraph: ParagraphOut | null;
}>();

const visible = defineModel<boolean>({ required: true });

const emit = defineEmits<{
  saved: [paragraph: ParagraphOut];
}>();

const { t } = useI18n();
const titlePath = ref<string[]>([]);
const content = ref('');
const submitting = ref(false);

const canSubmit = computed(() => content.value.trim() !== '');

watch(
  () => [visible.value, props.paragraph] as const,
  ([open, current]) => {
    if (!open) {
      return;
    }
    titlePath.value = [...(current?.title_path ?? [])];
    content.value = current?.content ?? '';
  },
  { immediate: true },
);

async function submit(): Promise<void> {
  if (!canSubmit.value || submitting.value) {
    return;
  }
  submitting.value = true;
  const body = { title_path: titlePath.value, content: content.value.trim() };
  try {
    const saved = props.paragraph
      ? await updateParagraph(
          { kbId: props.kbId, documentId: props.documentId, paragraphId: props.paragraph.id },
          body,
        )
      : await createParagraph(props.kbId, props.documentId, body);
    ElMessage.success(t('kbDocuments.toast.saved'));
    visible.value = false;
    emit('saved', saved);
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
    :title="paragraph ? t('kbDocuments.actions.edit') : t('kbDocuments.actions.addParagraph')"
    width="560px"
    append-to-body
    :close-on-click-modal="false"
  >
    <ElForm label-position="top" @submit.prevent="submit">
      <ElFormItem :label="t('kbDocuments.detail.paragraphTitlePath')">
        <TagListInput
          v-model="titlePath"
          name="paragraph_title_path"
          :max="MAX_TITLE_DEPTH"
          :max-length="MAX_TITLE_LENGTH"
          :placeholder="t('kbDocuments.detail.paragraphTitlePath')"
        />
      </ElFormItem>
      <ElFormItem :label="t('kbDocuments.detail.paragraphContent')" required>
        <ElInput
          v-model="content"
          name="paragraph_content"
          type="textarea"
          :rows="CONTENT_ROWS"
          :maxlength="MAX_PARAGRAPH_CHARS"
          show-word-limit
        />
      </ElFormItem>
    </ElForm>
    <template #footer>
      <ElButton @click="visible = false">{{ t('common.cancel') }}</ElButton>
      <ElButton type="primary" :loading="submitting" :disabled="!canSubmit" @click="submit">
        {{ t('kbDocuments.actions.save') }}
      </ElButton>
    </template>
  </ElDialog>
</template>
