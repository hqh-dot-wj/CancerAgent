<script setup lang="ts">
import { computed, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import type { DocumentDetailOut } from '@/api/knowledgeDocuments';
import KbUsagePopover from '../bases/KbUsagePopover.vue';
import { DOCUMENT_USAGE_DAYS, useKbUsage, usageRows } from '../bases/useKbUsage';
import { elapsedMs, formatDuration } from './documentFormat';
import StageTimings from './StageTimings.vue';

/**
 * 文档详情的读数：段落、分块（只数正文）、关联问题、处理耗时（就绪 − 本次构建开始）；
 * 近 90 天花费按用途列出，OCR、图片识别的花费在解析报告里，这里不重复，一笔都没有时不出现。
 * 下一行是本次构建各阶段的耗时。
 */
defineOptions({ name: 'DocumentReadouts' });

const props = defineProps<{
  kbId: string;
  detail: DocumentDetailOut;
}>();

/** 解析报告里已有花费的用途 */
const REPORTED_PURPOSES: readonly string[] = ['ocr', 'figure_describe'];

const { t } = useI18n();
const translator = { t: (key: string, named: Record<string, unknown>) => t(key, named) };
const { usage, reload } = useKbUsage({
  kbId: () => props.kbId,
  documentId: () => props.detail.id,
  days: DOCUMENT_USAGE_DAYS,
  enabled: () => true,
});

watch(
  () => props.detail.id,
  () => void reload(),
  { immediate: true },
);

const spent = computed(() => usageRows(usage.value, REPORTED_PURPOSES).length > 0);
const timings = computed(() => props.detail.stage_timings ?? {});

const readings = computed(() => {
  const { detail } = props;
  const items = [
    { key: 'paragraphs', label: t('kbDocuments.detail.paragraphs'), value: detail.paragraph_count },
    { key: 'chunks', label: t('kbDocuments.detail.chunks'), value: detail.chunk_count },
    { key: 'questions', label: t('kbDocuments.detail.questions'), value: detail.question_count },
  ].map((item) => ({ ...item, value: String(item.value) }));
  const ms = elapsedMs(detail.build_started_at, detail.ready_at);
  if (ms !== undefined) {
    const value = formatDuration(ms, translator);
    items.push({ key: 'buildTime', label: t('kbDocuments.detail.buildTime'), value });
  }
  return items;
});
</script>

<template>
  <div class="document-readouts">
    <div class="document-readouts__row">
      <span v-for="item in readings" :key="item.key" class="document-readouts__reading">
        <span class="document-readouts__label">{{ item.label }}</span>
        <span class="document-readouts__value">{{ item.value }}</span>
      </span>
      <KbUsagePopover
        v-if="spent"
        :label="t('kbDocuments.detail.cost')"
        :usage="usage"
        :exclude="REPORTED_PURPOSES"
      />
    </div>
    <div v-if="Object.keys(timings).length > 0" class="document-readouts__row">
      <span class="document-readouts__label">{{ t('kbDocuments.detail.stageTimings') }}</span>
      <StageTimings :timings="timings" />
    </div>
  </div>
</template>

<style scoped lang="scss">
.document-readouts {
  display: flex;
  flex-direction: column;
  gap: 8px;
  margin-bottom: 16px;

  &__row {
    display: flex;
    flex-wrap: wrap;
    gap: 8px 24px;
    align-items: baseline;
  }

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
}
</style>
