<script setup lang="ts">
import { EMPTY_VALUE } from '@agent-platform/shared';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import type { ReviewStatus } from '@/api/tools';
import StatusTag from '@/components/common/StatusTag.vue';
import { OPERATION_STATE_TONES, operationState } from '../toolStatus';

/** 操作的状态：可用、待复核、已变更、已移除、已停用（颜色 + 短词） */
defineOptions({ name: 'OperationStateTag' });

const props = defineProps<{
  reviewStatus?: ReviewStatus;
  enabled?: boolean;
}>();

const { t } = useI18n();
const state = computed(() =>
  props.reviewStatus === undefined
    ? undefined
    : operationState({ review_status: props.reviewStatus, enabled: props.enabled ?? true }),
);
</script>

<template>
  <StatusTag
    v-if="state"
    :tone="OPERATION_STATE_TONES[state]"
    :label="t(`tools.operations.state.${state}`)"
  />
  <span v-else>{{ EMPTY_VALUE }}</span>
</template>
