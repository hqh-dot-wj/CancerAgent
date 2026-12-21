<script setup lang="ts">
import { EMPTY_VALUE } from '@agent-platform/shared';
import { useI18n } from 'vue-i18n';
import type { ResourceStatus } from '@/api/modelHub';
import StatusTag from '@/components/common/StatusTag.vue';
import { RESOURCE_STATUS_TONES } from './options';

defineOptions({ name: 'ResourceStatusTag' });

/** 供应商、节点、模型、路由的状态：颜色 + 短词 */
defineProps<{
  status?: ResourceStatus;
}>();

const { t } = useI18n();
</script>

<template>
  <StatusTag
    v-if="status"
    :tone="RESOURCE_STATUS_TONES[status]"
    :label="t(`models.status.${status}`)"
  />
  <template v-else>{{ EMPTY_VALUE }}</template>
</template>
