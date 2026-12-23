<script setup lang="ts">
import { ElTag } from 'element-plus';
import type { StatusTone } from './types';

/** 状态标签：颜色加短词，不加解释句 */
withDefaults(
  defineProps<{
    tone?: StatusTone;
    label: string;
  }>(),
  { tone: 'info' },
);
</script>

<template>
  <ElTag :type="tone" size="small" disable-transitions>{{ label }}</ElTag>
</template>
