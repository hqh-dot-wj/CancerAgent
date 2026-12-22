<script setup lang="ts">
import { computed, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import type { KnowledgeBaseOut } from '@/api/knowledge';
import type { DocumentStatus } from '@/api/knowledgeDocuments';
import StatusTag from '@/components/common/StatusTag.vue';
import type { StatusTone } from '@/components/common/types';
import { formatSize } from '../documents/documentFormat';
import { mrr, percent } from '../eval/evalFormat';
import { kbAllows } from '../tabs';
import KbUsagePopover from './KbUsagePopover.vue';
import { KB_USAGE_DAYS, useKbUsage } from './useKbUsage';

/**
 * 详情页头下的读数：文档、段落、分块、关联问题、存储；评测过时加 Recall@5、MRR；最后是近 30 天花费，
 * 悬停按用途列出。删除中时最前面标「删除中」。有失败、处理中的文档时末尾出现「失败 n」「处理中 n」，
 * 能看文档页签时点击切过去并按这个状态筛选。
 */
defineOptions({ name: 'KbReadouts' });

const props = defineProps<{
  kb: KnowledgeBaseOut;
}>();

const emit = defineEmits<{
  showDocuments: [status: DocumentStatus];
}>();

interface DocumentFlag {
  status: DocumentStatus;
  tone: StatusTone;
  label: string;
}

const { t } = useI18n();
const viewable = computed(() => kbAllows(props.kb, 'view'));
const deleting = computed(() => props.kb.status === 'deleting');
const { usage, reload } = useKbUsage({
  kbId: () => props.kb.id,
  days: KB_USAGE_DAYS,
  enabled: () => viewable.value,
});

watch(
  () => props.kb,
  () => void reload(),
  { immediate: true },
);

const readings = computed(() => {
  const { kb } = props;
  const items = [
    { key: 'documents', label: t('kbBases.fields.documents'), value: String(kb.document_count) },
    { key: 'paragraphs', label: t('kbBases.fields.paragraphs'), value: String(kb.paragraph_count) },
    { key: 'chunks', label: t('kbBases.fields.chunks'), value: String(kb.chunk_count) },
    { key: 'questions', label: t('kbBases.fields.questions'), value: String(kb.question_count) },
    { key: 'storage', label: t('kbBases.fields.storage'), value: formatSize(kb.storage_bytes) },
  ];
  const evaluated = kb.last_eval;
  if (evaluated) {
    items.push(
      { key: 'recall', label: t('kbBases.readings.recall'), value: percent(evaluated.recall_at_5) },
      { key: 'mrr', label: t('kbBases.readings.mrr'), value: mrr(evaluated.mrr) },
    );
  }
  return items;
});

const flags = computed<DocumentFlag[]>(() => {
  const { failed_count: failed, processing_count: processing } = props.kb;
  const all: DocumentFlag[] = [
    { status: 'failed', tone: 'danger', label: t('kbBases.readings.failed', { n: failed }) },
    {
      status: 'processing',
      tone: 'primary',
      label: t('kbBases.readings.processing', { n: processing }),
    },
  ];
  return all.filter((flag) => (flag.status === 'failed' ? failed : processing) > 0);
});
</script>

<template>
  <div class="kb-readouts">
    <StatusTag v-if="deleting" tone="warning" :label="t('knowledge.baseStatus.deleting')" />
    <span v-for="item in readings" :key="item.key" class="kb-readouts__reading">
      <span class="kb-readouts__label">{{ item.label }}</span>
      <span class="kb-readouts__value">{{ item.value }}</span>
    </span>
    <KbUsagePopover v-if="viewable" :label="t('kbBases.readings.cost')" :usage="usage" />
    <span v-if="flags.length > 0" class="kb-readouts__flags">
      <button
        v-for="flag in flags"
        :key="flag.status"
        type="button"
        class="kb-readouts__flag"
        :disabled="!viewable"
        @click="emit('showDocuments', flag.status)"
      >
        <StatusTag :tone="flag.tone" :label="flag.label" />
      </button>
    </span>
  </div>
</template>

<style scoped lang="scss">
.kb-readouts {
  display: flex;
  flex-wrap: wrap;
  gap: 8px 24px;
  align-items: center;
  margin: -8px 0 16px;

  &__reading {
    display: flex;
    gap: 6px;
    align-items: baseline;
  }

  &__label {
    font-size: 13px;
    color: var(--ap-text-secondary);
  }

  &__value {
    font-size: 14px;
    font-weight: 500;
    font-variant-numeric: tabular-nums;
    color: var(--ap-text-primary);
  }

  &__flags {
    display: inline-flex;
    gap: 6px;
  }

  &__flag {
    padding: 0;
    cursor: pointer;
    background: none;
    border: none;

    &:disabled {
      cursor: default;
    }
  }
}
</style>
