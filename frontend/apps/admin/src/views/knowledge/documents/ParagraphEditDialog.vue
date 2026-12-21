<script setup lang="ts">
import { ElButton, ElDialog, ElForm, ElFormItem, ElInput, ElMessage } from 'element-plus';
import { computed, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import type { ParagraphOut } from '@/api/knowledgeDocuments';
import { createParagraph, updateParagraph } from '@/api/knowledgeParagraphs';
import { showProblem } from '@/api/problem';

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
const titleText = ref('');
const content = ref('');
const submitting = ref(false);

const canSubmit = computed(() => content.value.trim() !== '');

watch(
  () => [visible.value, props.paragraph] as const,
  ([open, current]) => {
    if (!open) {
      return;
    }
    titleText.value = current?.title_path?.join(' / ') ?? '';
    content.value = current?.content ?? '';
  },
  { immediate: true },
);

function parseTitlePath(raw: string): string[] {
  return raw
    .split('/')
    .map((part) => part.trim())
    .filter(Boolean);
}

async function submit(): Promise<void> {
  if (!canSubmit.value || submitting.value) {
    return;
  }
  submitting.value = true;
  const titlePath = parseTitlePath(titleText.value);
  const bodyContent = content.value.trim();
  try {
    const saved = props.paragraph
      ? await updateParagraph(
          { kbId: props.kbId, documentId: props.documentId, paragraphId: props.paragraph.id },
          { title_path: titlePath, content: bodyContent },
        )
      : await createParagraph(props.kbId, props.documentId, {
          title_path: titlePath,
          content: bodyContent,
        });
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
        <ElInput v-model="titleText" name="paragraph_title_path" />
      </ElFormItem>
      <ElFormItem :label="t('kbDocuments.detail.paragraphContent')" required>
        <ElInput v-model="content" name="paragraph_content" type="textarea" :rows="CONTENT_ROWS" />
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
