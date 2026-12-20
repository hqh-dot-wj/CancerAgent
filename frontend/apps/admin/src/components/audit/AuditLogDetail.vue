<script setup lang="ts">
import { EMPTY_VALUE } from '@agent-platform/shared';
import { CopyDocument } from '@element-plus/icons-vue';
import { ElButton, ElMessage } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import type { AuditLogOut } from '@/api/audit';
import { copyText } from '@/utils/clipboard';
import { summaryEntries } from './format';

/** 审计表格的展开行：排障字段（请求编号可复制）与 summary 键值 */
defineOptions({ name: 'AuditLogDetail' });

const props = defineProps<{
  log: AuditLogOut;
}>();

const { t } = useI18n();

const fields = computed(() => [
  { key: 'errorCode', value: props.log.error_code },
  { key: 'requestId', value: props.log.request_id, copyable: true },
  { key: 'traceId', value: props.log.trace_id },
  { key: 'userAgent', value: props.log.user_agent },
  { key: 'resourceId', value: props.log.resource_id },
]);

const entries = computed(() => summaryEntries(props.log.summary));

async function copy(value: string | null): Promise<void> {
  if (!value) {
    return;
  }
  if (await copyText(value)) {
    ElMessage.success(t('common.copied'));
  } else {
    ElMessage.error(t('common.copyFailed'));
  }
}
</script>

<template>
  <dl class="audit-detail">
    <div v-for="field in fields" :key="field.key" class="audit-detail__row">
      <dt class="audit-detail__label">{{ t(`audit.detail.${field.key}`) }}</dt>
      <dd class="audit-detail__value">
        <span class="audit-detail__text">{{ field.value || EMPTY_VALUE }}</span>
        <ElButton
          v-if="field.copyable && field.value"
          class="audit-detail__copy"
          link
          type="primary"
          :icon="CopyDocument"
          :aria-label="t('common.copy')"
          :title="t('common.copy')"
          @click="copy(field.value)"
        />
      </dd>
    </div>
    <div v-if="entries.length > 0" class="audit-detail__row">
      <dt class="audit-detail__label">{{ t('audit.detail.summary') }}</dt>
      <dd class="audit-detail__value">
        <dl class="audit-detail__summary">
          <div v-for="entry in entries" :key="entry.key" class="audit-detail__entry">
            <dt class="audit-detail__key">{{ entry.key }}</dt>
            <dd class="audit-detail__entry-value">
              <pre v-if="entry.block" class="audit-detail__json">{{ entry.value }}</pre>
              <span v-else class="audit-detail__text">{{ entry.value }}</span>
            </dd>
          </div>
        </dl>
      </dd>
    </div>
  </dl>
</template>

<style scoped lang="scss">
.audit-detail {
  display: grid;
  gap: 8px;
  padding: 4px 48px 4px 56px;
  margin: 0;
  font-size: 13px;
  line-height: 1.6;

  &__row,
  &__entry {
    display: grid;
    grid-template-columns: 96px minmax(0, 1fr);
    gap: 12px;
  }

  &__label,
  &__key {
    color: var(--ap-text-secondary);
  }

  &__value,
  &__entry-value {
    display: flex;
    gap: 4px;
    align-items: flex-start;
    min-width: 0;
    margin: 0;
    color: var(--ap-text-primary);
  }

  &__text {
    word-break: break-all;
  }

  &__copy {
    flex: none;
  }

  &__summary {
    display: grid;
    gap: 4px;
    width: 100%;
    margin: 0;
  }

  &__entry {
    grid-template-columns: minmax(96px, max-content) minmax(0, 1fr);
  }

  &__key {
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  }

  &__json {
    max-height: 240px;
    padding: 6px 8px;
    margin: 0;
    overflow: auto;
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    font-size: 12px;
    background: var(--ap-bg-page);
    border-radius: 4px;
  }
}
</style>
