<script setup lang="ts">
import { EMPTY_VALUE } from '@agent-platform/shared';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import type { SyncStatus, ToolStatus } from '@/api/tools';
import StatusTag from '@/components/common/StatusTag.vue';
import { TOOL_STATE_TONES, toolState } from './toolStatus';

/** 工具的状态：正常、已停用、已吊销、连接失败（已启用但最近一次同步失败） */
defineOptions({ name: 'ToolStateTag' });

const props = defineProps<{
  status?: ToolStatus;
  syncStatus?: SyncStatus;
}>();

const { t } = useI18n();
const state = computed(() => toolState({ status: props.status, sync_status: props.syncStatus }));
</script>

<template>
  <StatusTag v-if="state" :tone="TOOL_STATE_TONES[state]" :label="t(`tools.state.${state}`)" />
  <template v-else>{{ EMPTY_VALUE }}</template>
</template>
