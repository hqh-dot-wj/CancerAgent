<script setup lang="ts">
/**
 * 筛选行。控件不加字段标签，占位文字写字段名（「状态」「类型」），不写「全部」「请选择」；
 * 可清空（clearable）代替「全部」选项。
 */
defineSlots<{
  /** 筛选控件：ElInput、ElSelect */
  default?: () => unknown;
}>();
</script>

<template>
  <div class="filter-bar">
    <slot />
  </div>
</template>

<style scoped lang="scss">
.filter-bar {
  display: flex;
  flex-wrap: wrap;
  gap: 12px;
  align-items: center;
  margin-bottom: 12px;

  > :deep(.el-input),
  > :deep(.el-select) {
    width: 200px;
  }
}
</style>
