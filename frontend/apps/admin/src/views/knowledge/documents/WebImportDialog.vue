<script setup lang="ts">
import { ElButton, ElDialog, ElForm, ElFormItem, ElInput, ElMessage } from 'element-plus';
import { computed, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import { type DocumentOut, importWebPage } from '@/api/knowledgeDocuments';
import { showProblem } from '@/api/problem';
import {
  DOCUMENT_TAG_MAX_LENGTH,
  DOCUMENT_TAGS_MAX,
  FILENAME_MAX_LENGTH,
  URL_MAX_LENGTH,
} from '../limits';
import TagListInput from '@/components/common/TagListInput.vue';

defineOptions({ name: 'WebImportDialog' });

const props = defineProps<{
  kbId: string;
}>();

const visible = defineModel<boolean>({ required: true });

const emit = defineEmits<{
  imported: [document: DocumentOut];
}>();

const { t } = useI18n();
const url = ref('');
const docName = ref('');
const tags = ref<string[]>([]);
const submitting = ref(false);

const canSubmit = computed(() => /^https?:\/\/\S+/iu.test(url.value.trim()));

function reset(): void {
  url.value = '';
  docName.value = '';
  tags.value = [];
}

async function submit(): Promise<void> {
  if (!canSubmit.value || submitting.value) {
    return;
  }
  submitting.value = true;
  try {
    const created = await importWebPage(props.kbId, {
      url: url.value.trim(),
      name: docName.value.trim() || null,
      tags: [...tags.value],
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
    :title="t('kbDocuments.webDialog.title')"
    width="500px"
    append-to-body
    :close-on-click-modal="false"
    @closed="reset"
  >
    <ElForm label-position="top" @submit.prevent="submit">
      <ElFormItem :label="t('kbDocuments.webDialog.url')" required>
        <ElInput v-model="url" name="web_url" placeholder="https://" :maxlength="URL_MAX_LENGTH" />
      </ElFormItem>
      <ElFormItem :label="t('kbDocuments.webDialog.name')">
        <ElInput v-model="docName" name="web_name" :maxlength="FILENAME_MAX_LENGTH" />
      </ElFormItem>
      <ElFormItem :label="t('kbDocuments.fields.tags')">
        <TagListInput
          v-model="tags"
          name="web_tags"
          :max="DOCUMENT_TAGS_MAX"
          :max-length="DOCUMENT_TAG_MAX_LENGTH"
          :placeholder="t('kbDocuments.fields.tags')"
        />
      </ElFormItem>
    </ElForm>
    <template #footer>
      <ElButton @click="visible = false">{{ t('common.cancel') }}</ElButton>
      <ElButton type="primary" :loading="submitting" :disabled="!canSubmit" @click="submit">
        {{ t('kbDocuments.webDialog.submit') }}
      </ElButton>
    </template>
  </ElDialog>
</template>
