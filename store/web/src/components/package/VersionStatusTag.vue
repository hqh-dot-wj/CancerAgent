<script setup lang="ts">
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import type { VersionBrief } from '@/api/types';
import StatusTag from '@/components/common/StatusTag.vue';
import { STATUS_TONES } from './versionStatus';

/** 版本的状态；撤回、恢复、吊销已经提交、还没生效时，显示「撤回中」这样的词 */
const props = defineProps<{
  version: Pick<VersionBrief, 'status' | 'pending_status'>;
}>();

const { t } = useI18n();
const shown = computed(() => {
  const { status, pending_status: pending } = props.version;
  return pending === null
    ? { tone: STATUS_TONES[status], label: t(`packages.status.${status}`) }
    : { tone: 'primary' as const, label: t(`packages.pending.${pending}`) };
});
</script>

<template>
  <StatusTag :tone="shown.tone" :label="shown.label" />
</template>
