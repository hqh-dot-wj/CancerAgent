<script setup lang="ts">
import { computed } from 'vue';
import { textParts } from '@/utils/hiddenText';

/**
 * 按纯文本显示别处来的内容（模型给的参数、文件名、脚本源码），看不见的字符写成标出来的转义。
 * @example <pre><PlainText :text="file.text" /></pre>
 */
const props = defineProps<{ text: string }>();

const parts = computed(() => textParts(props.text));
</script>

<template>
  <span>
    <template v-for="(part, index) in parts" :key="index">
      <mark v-if="part.hidden" class="plain-text__hidden">{{ part.text }}</mark>
      <template v-else>{{ part.text }}</template>
    </template>
  </span>
</template>

<style scoped lang="scss">
.plain-text__hidden {
  padding: 0 2px;
  color: var(--el-color-danger);
  background: var(--el-color-danger-light-9);
  border-radius: 2px;
}
</style>
