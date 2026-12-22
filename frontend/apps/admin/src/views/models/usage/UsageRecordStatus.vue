<script setup lang="ts">
import { EMPTY_VALUE } from '@agent-platform/shared';
import { ElTooltip } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import type { UsageRecordOut } from '@/api/modelHubUsage';
import StatusTag from '@/components/common/StatusTag.vue';
import { useUsageLabels } from './useUsageLabels';

/** 明细的状态：「成功」「失败」；失败时悬停显示错误码文案 */
const props = defineProps<{
  record: Partial<Pick<UsageRecordOut, 'status' | 'error_code'>>;
}>();

const { t } = useI18n();
const { errorText } = useUsageLabels();

const failed = computed(() => props.record.status === 'error');
const label = computed(() =>
  props.record.status ? t(`modelUsage.status.${props.record.status}`) : EMPTY_VALUE,
);
const reason = computed(() => (failed.value ? errorText(props.record.error_code) : ''));
</script>

<template>
  <ElTooltip v-if="reason" placement="top" popper-class="usage-record-status__tooltip">
    <template #content>
      <span class="usage-record-status__reason">{{ reason }}</span>
    </template>
    <StatusTag class="usage-record-status is-explained" tone="danger" :label="label" />
  </ElTooltip>
  <StatusTag
    v-else
    class="usage-record-status"
    :tone="failed ? 'danger' : 'success'"
    :label="label"
  />
</template>

<style scoped lang="scss">
.usage-record-status.is-explained {
  cursor: help;
}

:global(.usage-record-status__tooltip) {
  max-width: 360px;
  overflow-wrap: anywhere;
}
</style>
