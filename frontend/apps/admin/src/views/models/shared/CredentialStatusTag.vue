<script setup lang="ts">
import { EMPTY_VALUE } from '@agent-platform/shared';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import type { CredentialStatus } from '@/api/modelHub';
import StatusTag from '@/components/common/StatusTag.vue';
import { CREDENTIAL_STATUS_TONES, credentialStatusAt } from './options';

defineOptions({ name: 'CredentialStatusTag' });

/**
 * 凭据的状态：正常、冷却中、额度用尽、无效、已停用。
 * 冷却中、额度用尽过了 cooldownUntil 时按「正常」显示（见 credentialStatusAt）。
 */
const props = defineProps<{
  status?: CredentialStatus;
  cooldownUntil?: string | null;
}>();

const { t } = useI18n();
const shown = computed(() =>
  props.status ? credentialStatusAt(props.status, props.cooldownUntil) : undefined,
);
</script>

<template>
  <StatusTag
    v-if="shown"
    :tone="CREDENTIAL_STATUS_TONES[shown]"
    :label="t(`models.credentialStatus.${shown}`)"
  />
  <template v-else>{{ EMPTY_VALUE }}</template>
</template>
