<script setup lang="ts">
/**
 * 节点卡片上的一行短标签（输入字段名、知识库名、输出名……），超出卡片宽度的换行，单个标签过长时省略。
 * more 跟在最后，是不成标签的补充（如「等 3 个」）。没有标签时不渲染。
 */
defineOptions({ name: 'SummaryTags' });

withDefaults(defineProps<{ items: readonly string[]; more?: string }>(), { more: '' });
</script>

<template>
  <div v-if="items.length > 0" class="summary-tags">
    <span v-for="(item, index) in items" :key="index" class="summary-tags__tag" :title="item">
      {{ item }}
    </span>
    <span v-if="more" class="summary-tags__more">{{ more }}</span>
  </div>
</template>

<style scoped lang="scss">
.summary-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
  align-items: center;
  min-width: 0;

  &__tag {
    max-width: 100%;
    padding: 0 6px;
    overflow: hidden;
    text-overflow: ellipsis;
    font-size: 12px;
    line-height: 20px;
    color: var(--el-text-color-regular);
    white-space: nowrap;
    background: var(--el-fill-color);
    border-radius: 4px;
  }

  &__more {
    font-size: 12px;
    line-height: 20px;
    color: var(--ap-text-secondary);
    white-space: nowrap;
  }
}
</style>
