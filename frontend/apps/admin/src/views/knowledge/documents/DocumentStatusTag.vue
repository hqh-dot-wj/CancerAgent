<script setup lang="ts">
import { EMPTY_VALUE } from '@agent-platform/shared';
import { ElTooltip } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import type { DocumentOut } from '@/api/knowledgeDocuments';
import StatusTag from '@/components/common/StatusTag.vue';
import { statusTone } from './documentFormat';

/**
 * 文档状态：颜色 + 短词；处理中后面接阶段（「处理中 · 解析」）；
 * 失败时悬停显示失败原因（错误码文案）和 error_detail。
 */
const props = defineProps<{
  document: Partial<Pick<DocumentOut, 'status' | 'stage' | 'error_code' | 'error_detail'>>;
}>();

const { t, te } = useI18n();

const tone = computed(() => statusTone(props.document.status));

const label = computed(() => {
  const { status, stage } = props.document;
  if (!status) {
    return EMPTY_VALUE;
  }
  const word = t(`knowledge.status.${status}`);
  if (status !== 'processing' || !stage) {
    return word;
  }
  return t('kbDocuments.statusWithStage', { status: word, stage: t(`knowledge.stage.${stage}`) });
});

/** 不认识的错误码原样显示 */
const reason = computed(() => {
  const code = props.document.error_code;
  if (!code) {
    return '';
  }
  const key = `knowledge.documentErrors.${code}`;
  return te(key) ? t(key) : code;
});

const detail = computed(() => props.document.error_detail ?? '');
const explained = computed(
  () => props.document.status === 'failed' && Boolean(reason.value || detail.value),
);
</script>

<template>
  <ElTooltip v-if="explained" placement="top" popper-class="document-status__tooltip">
    <template #content>
      <p v-if="reason" class="document-status__reason">{{ reason }}</p>
      <p v-if="detail" class="document-status__detail">{{ detail }}</p>
    </template>
    <StatusTag class="document-status is-explained" :tone="tone" :label="label" />
  </ElTooltip>
  <StatusTag v-else class="document-status" :tone="tone" :label="label" />
</template>

<style scoped lang="scss">
.document-status.is-explained {
  cursor: help;
}

:global(.document-status__tooltip) {
  max-width: 360px;
}

.document-status__reason,
.document-status__detail {
  margin: 0;
  line-height: 1.5;
  overflow-wrap: anywhere;
}

.document-status__detail {
  margin-top: 4px;
  opacity: 0.85;
}
</style>
