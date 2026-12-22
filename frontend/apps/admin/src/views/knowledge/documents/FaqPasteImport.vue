<script setup lang="ts">
import { Upload } from '@element-plus/icons-vue';
import { ElButton, ElInput, ElMessage } from 'element-plus';
import { ref } from 'vue';
import { useI18n } from 'vue-i18n';
import { decodeCsv, type FaqDraft, faqDrafts } from './faqTable';

/**
 * 问答导入的两种来源：粘贴表格（从 Excel 复制的制表符分隔文本）、CSV 文件。
 * 解析出的问答交给弹窗的预览表（emit parsed）；一条都没有时提示，不改预览。
 */
defineOptions({ name: 'FaqPasteImport' });

const emit = defineEmits<{
  parsed: [drafts: FaqDraft[]];
}>();

const PASTE_ROWS = 4;
const CSV_ACCEPT = '.csv,text/csv';

const { t } = useI18n();
const pasted = ref('');
const picker = ref<HTMLInputElement>();

function deliver(text: string): boolean {
  const drafts = faqDrafts(text);
  if (drafts.length === 0) {
    ElMessage.warning(t('kbDocuments.faqDialog.parsedNone'));
    return false;
  }
  ElMessage.success(t('kbDocuments.faqDialog.parsed', { n: drafts.length }));
  emit('parsed', drafts);
  return true;
}

function parsePasted(): void {
  if (deliver(pasted.value)) {
    pasted.value = '';
  }
}

async function onPicked(): Promise<void> {
  const input = picker.value;
  const file = input?.files?.[0];
  if (!input || !file) {
    return;
  }
  // 清空后再选同一个文件也会触发 change
  input.value = '';
  try {
    deliver(decodeCsv(await file.arrayBuffer()));
  } catch {
    ElMessage.error(t('kbDocuments.queue.readFailed'));
  }
}
</script>

<template>
  <div class="faq-paste">
    <ElInput
      v-model="pasted"
      name="faq_paste"
      type="textarea"
      :rows="PASTE_ROWS"
      :placeholder="t('kbDocuments.faqDialog.pastePlaceholder')"
      :aria-label="t('kbDocuments.faqDialog.paste')"
    />
    <div class="faq-paste__actions">
      <ElButton :disabled="pasted.trim() === ''" @click="parsePasted">
        {{ t('kbDocuments.faqDialog.parse') }}
      </ElButton>
      <ElButton :icon="Upload" @click="picker?.click()">
        {{ t('kbDocuments.faqDialog.csv') }}
      </ElButton>
      <input
        ref="picker"
        class="faq-paste__picker"
        type="file"
        name="faq_csv"
        :accept="CSV_ACCEPT"
        @change="onPicked"
      />
    </div>
  </div>
</template>

<style scoped lang="scss">
.faq-paste {
  display: flex;
  flex-direction: column;
  gap: 8px;
  margin-bottom: 12px;

  &__actions {
    display: flex;
    gap: 8px;

    :deep(.el-button + .el-button) {
      margin-left: 0;
    }
  }

  &__picker {
    display: none;
  }
}
</style>
