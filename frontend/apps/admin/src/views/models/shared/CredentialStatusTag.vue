<script setup lang="ts">
import { EMPTY_VALUE } from '@agent-platform/shared';
import { useI18n } from 'vue-i18n';
import type { CredentialStatus } from '@/api/modelHub';
import StatusTag from '@/components/common/StatusTag.vue';
import { CREDENTIAL_STATUS_TONES } from './options';

defineOptions({ name: 'CredentialStatusTag' });

/** 凭据的状态：正常、冷却中、额度用尽、无效、已停用 */
defineProps<{
  status?: CredentialStatus;
}>();

const { t } = useI18n();
</script>

<template>
  <StatusTag
    v-if="status"
    :tone="CREDENTIAL_STATUS_TONES[status]"
    :label="t(`models.credentialStatus.${status}`)"
  />
  <template v-else>{{ EMPTY_VALUE }}</template>
</template>
