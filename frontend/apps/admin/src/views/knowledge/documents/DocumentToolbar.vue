<script setup lang="ts">
import { Upload } from '@element-plus/icons-vue';
import { ElButton, ElInput, ElOption, ElSelect } from 'element-plus';
import { computed, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import type { TagCountOut } from '@/api/knowledge';
import { type DocumentSourceType, UPLOAD_EXTENSIONS } from '@/api/knowledgeDocuments';
import FilterBar from '@/components/common/FilterBar.vue';
import { useDebounced } from '@/composables/useDebounced';
import { DOCUMENT_TAGS_MAX } from '../limits';
import { DOCUMENT_STATUSES } from './documentFormat';
import type { DocumentFilters } from './useDocumentList';

/**
 * 文档页签的工具栏：左侧状态、标签（多选，选项是本库已有的标签）、来源、有效期、文件名筛选
 * （每次变化给出新对象）；右侧「上传」「导入问答」「导入网页」（要 edit）。
 */
withDefaults(
  defineProps<{
    uploadable: boolean;
    allowExternal?: boolean;
    /** 本库文档的标签和文档数 */
    tagOptions?: readonly TagCountOut[];
  }>(),
  { allowExternal: false, tagOptions: () => [] },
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
const SOURCE_TYPES: readonly DocumentSourceType[] = ['file', 'faq', 'web'];

const { t } = useI18n();
const keyword = ref(model.value.q);
const picker = ref<HTMLInputElement>();

const search = useDebounced((value: string) => {
  const q = value.trim();
  if (q !== model.value.q) {
    model.value = { ...model.value, q };
  }
});

/** 一项筛选的双向绑定；清空（ElSelect 给 ''、null 或 []）时去掉这一项 */
function filterModel<K extends keyof DocumentFilters>(key: K) {
  return computed({
    get: () => model.value[key],
    set: (value: DocumentFilters[K] | '' | null) => {
      const empty = value === '' || value === null || (Array.isArray(value) && value.length === 0);
      model.value = { ...model.value, [key]: empty ? undefined : value };
    },
  });
}

const status = filterModel('status');
const tags = filterModel('tags');
const sourceType = filterModel('source_type');
const expired = filterModel('expired');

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
    <ElSelect
      v-model="tags"
      class="document-toolbar__tags"
      :placeholder="t('kbDocuments.fields.tags')"
      :aria-label="t('kbDocuments.fields.tags')"
      multiple
      :multiple-limit="DOCUMENT_TAGS_MAX"
      collapse-tags
      collapse-tags-tooltip
      filterable
      clearable
    >
      <ElOption v-for="item in tagOptions" :key="item.tag" :value="item.tag" :label="item.tag">
        <span class="document-toolbar__tag">
          <span>{{ item.tag }}</span>
          <span class="document-toolbar__count">{{ item.count }}</span>
        </span>
      </ElOption>
    </ElSelect>
    <ElSelect
      v-model="sourceType"
      :placeholder="t('kbDocuments.filters.source')"
      :aria-label="t('kbDocuments.filters.source')"
      clearable
    >
      <ElOption
        v-for="value in SOURCE_TYPES"
        :key="value"
        :value="value"
        :label="t(`kbDocuments.sourceType.${value}`)"
      />
    </ElSelect>
    <ElSelect
      v-model="expired"
      :placeholder="t('kbDocuments.filters.expiry')"
      :aria-label="t('kbDocuments.filters.expiry')"
      clearable
    >
      <ElOption :value="false" :label="t('kbDocuments.filters.unexpired')" />
      <ElOption :value="true" :label="t('kbDocuments.expired')" />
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
.document-toolbar {
  &__picker {
    display: none;
  }

  &__tag {
    display: flex;
    gap: 12px;
    justify-content: space-between;
  }

  &__count {
    color: var(--ap-text-secondary);
  }
}
</style>
