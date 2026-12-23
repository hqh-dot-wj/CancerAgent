<script setup lang="ts">
import PlainText from '@/components/common/PlainText.vue';

/** 脚本的命令行参数、写入的文件名：一项一行，等宽，原样显示；一项里有换行时也看得出是同一项 */
defineProps<{ items: readonly string[] }>();
</script>

<template>
  <ol class="argument-lines">
    <li v-for="(item, index) in items" :key="index" class="argument-lines__item">
      <PlainText :text="item" />
    </li>
  </ol>
</template>

<style scoped lang="scss">
.argument-lines {
  display: grid;
  gap: 2px;
  padding: 0;
  margin: 0;
  list-style: none;

  // 空的一项也占一行
  &__item {
    min-height: 18px;
    padding: 2px 8px;
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    font-size: 12px;
    line-height: 18px;
    color: var(--ap-text-primary);
    overflow-wrap: anywhere;
    white-space: pre-wrap;
    background: var(--ap-bg-page);
    border-radius: 4px;
  }
}
</style>
