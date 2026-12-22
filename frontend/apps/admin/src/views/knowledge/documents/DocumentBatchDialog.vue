<script setup lang="ts">
import { ElButton, ElDatePicker, ElDialog, ElOption, ElSelect } from 'element-plus';
import { computed, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import type { DocumentBatchIn } from '@/api/knowledgeDocuments';
import { DOCUMENT_TAG_MAX_LENGTH, DOCUMENT_TAGS_MAX } from '../limits';
import TagListInput from '@/components/common/TagListInput.vue';
import type { BatchInputAction } from './documentBatch';

/**
 * 批量操作要填的内容：加标签（条目输入）、移除标签（从选中文档已有的标签里选）、设有效期（清空即永不过期）。
 * 确定后给出请求里的 tags 或 expires_at，由批量条去提交。
 */
defineOptions({ name: 'DocumentBatchDialog' });

const props = withDefaults(
  defineProps<{
    action: BatchInputAction;
    /** 选中文档上已有的标签 */
    existingTags?: readonly string[];
    submitting?: boolean;
  }>(),
  { existingTags: () => [], submitting: false },
);

const visible = defineModel<boolean>({ required: true });

const emit = defineEmits<{
  submit: [input: Pick<DocumentBatchIn, 'tags' | 'expires_at'>];
}>();

const TITLE_KEYS: Readonly<Record<BatchInputAction, string>> = {
  add_tags: 'kbDocuments.batch.addTags',
  remove_tags: 'kbDocuments.batch.removeTags',
  set_expires: 'kbDocuments.batch.setExpires',
};

const { t } = useI18n();
const tags = ref<string[]>([]);
const expiresAt = ref<string | null>(null);

const ready = computed(() => props.action === 'set_expires' || tags.value.length > 0);

watch(visible, (open) => {
  if (open) {
    tags.value = [];
    expiresAt.value = null;
  }
});

function submit(): void {
  if (!ready.value || props.submitting) {
    return;
  }
  emit(
    'submit',
    props.action === 'set_expires' ? { expires_at: expiresAt.value } : { tags: [...tags.value] },
  );
}
</script>

<template>
  <ElDialog v-model="visible" :title="t(TITLE_KEYS[action])" width="440px" append-to-body>
    <TagListInput
      v-if="action === 'add_tags'"
      v-model="tags"
      name="batch_tags"
      :max="DOCUMENT_TAGS_MAX"
      :max-length="DOCUMENT_TAG_MAX_LENGTH"
      :placeholder="t('kbDocuments.fields.tags')"
    />
    <ElSelect
      v-else-if="action === 'remove_tags'"
      v-model="tags"
      class="batch-dialog__field"
      :placeholder="t('kbDocuments.fields.tags')"
      :aria-label="t('kbDocuments.fields.tags')"
      multiple
      filterable
    >
      <ElOption v-for="tag in existingTags" :key="tag" :value="tag" :label="tag" />
    </ElSelect>
    <ElDatePicker
      v-else
      v-model="expiresAt"
      class="batch-dialog__field"
      type="datetime"
      value-format="YYYY-MM-DDTHH:mm:ss[Z]"
      :placeholder="t('kbDocuments.detail.neverExpire')"
      :aria-label="t('kbDocuments.detail.expiresAt')"
      clearable
    />
    <template #footer>
      <ElButton @click="visible = false">{{ t('common.cancel') }}</ElButton>
      <ElButton type="primary" :loading="submitting" :disabled="!ready" @click="submit">
        {{ t('kbDocuments.batch.apply') }}
      </ElButton>
    </template>
  </ElDialog>
</template>

<style scoped lang="scss">
.batch-dialog__field {
  width: 100%;

  // 日期选择器的根节点自带固定宽度
  &:deep(.el-input__wrapper) {
    width: 100%;
  }
}
</style>
