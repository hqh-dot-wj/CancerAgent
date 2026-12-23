<script setup lang="ts">
import { EMPTY_VALUE } from '@agent-platform/shared';
import type { RiskLevel } from '@/api/store';
import StatusTag from '@/components/common/StatusTag.vue';
import { RISK_TONES } from './risk';

/** 风险等级 L0–L3，用颜色区分（store-v1.md 3.6）；包还没有正式版时没有 */
defineOptions({ name: 'RiskTag' });

withDefaults(
  defineProps<{
    risk?: RiskLevel | null;
  }>(),
  { risk: null },
);
</script>

<template>
  <StatusTag v-if="risk" :tone="RISK_TONES[risk]" :label="risk" />
  <template v-else>{{ EMPTY_VALUE }}</template>
</template>
