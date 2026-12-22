<script setup lang="ts">
import { useI18n } from 'vue-i18n';
import StatusTag from '@/components/common/StatusTag.vue';
import { type AnyRunStatus, STATUS_TONE } from './runFormat';

/**
 * 运行、步骤、节点的状态：颜色加短词（admin-agent-v1.md 第 5.3 节）。
 * 运行中 primary、成功 success、失败 danger、跳过 info、已暂停 warning、已停止 info、已中断 danger。
 */
defineProps<{ status: AnyRunStatus }>();

const { t } = useI18n();
</script>

<template>
  <StatusTag :tone="STATUS_TONE[status]" :label="t(`agentRuns.status.${status}`)" />
</template>
