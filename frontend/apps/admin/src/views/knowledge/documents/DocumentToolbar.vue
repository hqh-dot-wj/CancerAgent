<script setup lang="ts">
import { Upload } from '@element-plus/icons-vue';
import { ElButton, ElInput, ElOption, ElSelect } from 'element-plus';
import { computed, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import { type DocumentStatus, UPLOAD_EXTENSIONS } from '@/api/knowledgeDocuments';
import FilterBar from '@/components/common/FilterBar.vue';
import { useDebounced } from '@/composables/useDebounced';
import { DOCUMENT_STATUSES } from './documentFormat';
import type { DocumentFilters } from './useDocumentList';

/**
 * 文档页签的工具栏：左侧状态、文件名筛选（每次变化给出新对象）；右侧「上传」「导入问答」「导入网页」（要 edit）。
 */
withDefaults(
  defineProps<{
    uploadable: boolean;
    allowExternal?: boolean;
  }>(),
  { allowExternal: false },
);

const model = defineModel<DocumentFilters>({ required: true });

const emit = defineEmits<{
  pick: [files: File[]];
  importFaq: [];
  importWeb: [];
}>();

/** 与后端列表接口 q 的上限一致 */
const SEARCH_MAX_LENGTH = 128;
const ACCEPT = UPLOAD_EXTENSIONS.join(',');

const { t } = useI18n();
const keyword = ref(model.value.q);
const picker = ref<HTMLInputElement>();

const search = useDebounced((value: string) => {
  const q = value.trim();
  if (q !== model.value.q) {
    model.value = { ...model.value, q };
  }
});

const status = computed({
  get: () => model.value.status,
  set: (value: DocumentStatus | undefined) => {
    model.value = { ...model.value, status: value || undefined };
  },
});

function onPicked(): void {
  const input = picker.value;
  if (!input?.files?.length) {
    return;
  }
  emit('pick', Array.from(input.files));
  // 清空后再选同一批文件也会触发 change
  input.value = '';
}
</script>

<template>
  <FilterBar>
    <ElSelect
      v-model="status"
      :placeholder="t('kbDocuments.fields.status')"
      :aria-label="t('kbDocuments.fields.status')"
      clearable
    >
      <ElOption
        v-for="value in DOCUMENT_STATUSES"
        :key="value"
        :value="value"
        :label="t(`knowledge.status.${value}`)"
      />
    </ElSelect>
    <ElInput
      v-model="keyword"
      :placeholder="t('kbDocuments.search')"
      :aria-label="t('kbDocuments.search')"
      :maxlength="SEARCH_MAX_LENGTH"
      clearable
      @input="search.schedule"
      @change="search.flush"
      @clear="search.flush('')"
    />
    <template v-if="uploadable" #actions>
      <ElButton plain @click="emit('importFaq')">
        {{ t('kbDocuments.importFaq') }}
      </ElButton>
      <ElButton
        plain
        :disabled="!allowExternal"
        :title="!allowExternal ? t('kbBases.externalParseHint') : undefined"
        @click="emit('importWeb')"
      >
        {{ t('kbDocuments.importWeb') }}
      </ElButton>
      <ElButton type="primary" :icon="Upload" @click="picker?.click()">
        {{ t('kbDocuments.upload') }}
      </ElButton>
      <input
        ref="picker"
        class="document-toolbar__picker"
        type="file"
        multiple
        :accept="ACCEPT"
        @change="onPicked"
      />
    </template>
  </FilterBar>
</template>

<style scoped lang="scss">
.document-toolbar__picker {
  display: none;
}
</style>
