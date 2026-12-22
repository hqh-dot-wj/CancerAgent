<script setup lang="ts">
import { formatDateTime } from '@agent-platform/shared';
import {
  ElButton,
  ElDatePicker,
  ElDescriptions,
  ElDescriptionsItem,
  ElInput,
  ElMessage,
  ElTag,
} from 'element-plus';
import { computed, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import {
  type DocumentDetailOut,
  type DocumentOut,
  updateDocumentMeta,
} from '@/api/knowledgeDocuments';
import { showProblem } from '@/api/problem';
import { DOCUMENT_TAG_MAX_LENGTH, DOCUMENT_TAGS_MAX } from '../limits';

const COLUMNS = 2;

defineOptions({ name: 'DocumentMetaBar' });

const props = withDefaults(
  defineProps<{
    kbId: string;
    detail: DocumentDetailOut;
    editable?: boolean;
  }>(),
  { editable: false },
);

const emit = defineEmits<{
  updated: [doc: DocumentOut];
}>();

const { t } = useI18n();
const tags = ref<string[]>([]);
const tagInput = ref('');
const expiresAt = ref<string | null>(null);
const saving = ref(false);

watch(
  () => props.detail,
  (current) => {
    tags.value = [...(current.tags ?? [])];
    expiresAt.value = current.expires_at ?? null;
  },
  { immediate: true },
);

const visibleInReadonly = computed(
  () =>
    Boolean(props.detail.source_url) ||
    (props.detail.tags?.length ?? 0) > 0 ||
    Boolean(props.detail.expires_at),
);

const dirty = computed(() => {
  const prevTags = props.detail.tags ?? [];
  const sameTags =
    tags.value.length === prevTags.length &&
    tags.value.every((value, idx) => value === prevTags[idx]);
  return !sameTags || (expiresAt.value ?? null) !== (props.detail.expires_at ?? null);
});

function addTag(): void {
  const clean = tagInput.value.trim();
  if (clean && !tags.value.includes(clean)) {
    tags.value = [...tags.value, clean];
  }
  tagInput.value = '';
}

function removeTag(target: string): void {
  tags.value = tags.value.filter((item) => item !== target);
}

async function save(): Promise<void> {
  if (!dirty.value || saving.value) {
    return;
  }
  saving.value = true;
  try {
    const updated = await updateDocumentMeta(props.kbId, props.detail.id, {
      tags: tags.value,
      expires_at: expiresAt.value,
    });
    ElMessage.success(t('kbDocuments.toast.saved'));
    emit('updated', updated);
  } catch (error) {
    showProblem(error);
  } finally {
    saving.value = false;
  }
}
</script>

<template>
  <ElDescriptions
    v-if="editable || visibleInReadonly"
    :column="COLUMNS"
    border
    class="document-meta"
  >
    <ElDescriptionsItem
      v-if="detail.source_url"
      :label="t('kbDocuments.detail.sourceUrl')"
      :span="COLUMNS"
    >
      <a
        :href="detail.source_url"
        target="_blank"
        rel="noopener noreferrer"
        class="document-meta__link"
      >
        {{ detail.source_url }}
      </a>
    </ElDescriptionsItem>
    <ElDescriptionsItem :label="t('kbDocuments.fields.tags')" :span="COLUMNS">
      <div class="document-meta__tags">
        <ElTag
          v-for="tag in tags"
          :key="tag"
          size="small"
          type="info"
          :closable="editable"
          @close="removeTag(tag)"
        >
          {{ tag }}
        </ElTag>
        <ElInput
          v-if="editable && tags.length < DOCUMENT_TAGS_MAX"
          v-model="tagInput"
          size="small"
          class="document-meta__tag-input"
          :maxlength="DOCUMENT_TAG_MAX_LENGTH"
          :placeholder="t('kbDocuments.fields.tags')"
          :aria-label="t('kbDocuments.fields.tags')"
          @keydown.enter.prevent="addTag"
          @blur="addTag"
        />
      </div>
    </ElDescriptionsItem>
    <ElDescriptionsItem :label="t('kbDocuments.detail.expiresAt')" :span="COLUMNS">
      <div class="document-meta__expires">
        <ElDatePicker
          v-if="editable"
          v-model="expiresAt"
          type="datetime"
          size="small"
          value-format="YYYY-MM-DDTHH:mm:ss[Z]"
          :placeholder="t('kbDocuments.detail.neverExpire')"
          clearable
        />
        <span v-else>
          {{
            detail.expires_at
              ? formatDateTime(detail.expires_at)
              : t('kbDocuments.detail.neverExpire')
          }}
        </span>
        <ElButton
          v-if="editable && dirty"
          type="primary"
          size="small"
          :loading="saving"
          @click="save"
        >
          {{ t('kbDocuments.actions.save') }}
        </ElButton>
      </div>
    </ElDescriptionsItem>
  </ElDescriptions>
</template>

<style scoped lang="scss">
.document-meta {
  margin-top: 12px;

  &__link {
    color: var(--el-color-primary);
    word-break: break-all;
  }

  &__tags {
    display: flex;
    flex-wrap: wrap;
    gap: 6px;
    align-items: center;
  }

  &__tag-input {
    width: 180px;
  }

  &__expires {
    display: flex;
    gap: 12px;
    align-items: center;
  }
}
</style>
