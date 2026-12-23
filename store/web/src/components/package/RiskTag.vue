<script setup lang="ts">
import type { RiskLevel } from '@/api/types';
import StatusTag from '@/components/common/StatusTag.vue';
import { EMPTY_VALUE } from '@/utils/format';
import { RISK_TONES } from './versionStatus';

/** 风险等级 L0–L3，用颜色区分；结构检查通过以前还没有 */
defineProps<{
  risk: RiskLevel | null;
}>();
</script>

<template>
  <StatusTag v-if="risk" :tone="RISK_TONES[risk]" :label="risk" />
  <span v-else>{{ EMPTY_VALUE }}</span>
</template>
