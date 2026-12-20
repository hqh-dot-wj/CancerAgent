<script setup lang="ts">
/**
 * 筛选行容器。控件不加字段标签，占位文字写字段名（「状态」「部门」「操作时间」），
 * 不写「全部」「请选择」；可清空（clearable）代替「全部」选项。
 * 输入框、下拉默认 200px 宽，日期范围 360px；右侧 actions 插槽放与列表相关的操作（如导出）。
 * @example
 * <FilterBar>
 *   <ElInput v-model="filters.q" :placeholder="t('iam.users.search')" clearable />
 *   <ElSelect v-model="filters.status" :placeholder="t('iam.users.statusField')" clearable>…</ElSelect>
 *   <template #actions><ElButton>导出</ElButton></template>
 * </FilterBar>
 */
defineSlots<{
  /** 筛选控件 */
  default?: () => unknown;
  /** 右侧操作 */
  actions?: () => unknown;
}>();
</script>

<template>
  <div class="filter-bar">
    <div class="filter-bar__filters">
      <slot />
    </div>
    <div v-if="$slots.actions" class="filter-bar__actions">
      <slot name="actions" />
    </div>
  </div>
</template>

<style scoped lang="scss">
.filter-bar {
  display: flex;
  flex-wrap: wrap;
  gap: 12px;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 12px;

  &__filters {
    display: flex;
    flex: 1;
    flex-wrap: wrap;
    gap: 12px;
    align-items: center;
    min-width: 0;

    > :deep(.el-input),
    > :deep(.el-select),
    > :deep(.el-select-v2),
    > :deep(.el-tree-select),
    > :deep(.el-cascader) {
      width: 200px;
    }

    // 范围选择器的根节点带 el-input__wrapper（flex-grow: 1），不禁掉会撑满整行
    > :deep(.el-date-editor--daterange),
    > :deep(.el-date-editor--datetimerange) {
      flex: none;
      width: 360px;
    }
  }

  &__actions {
    display: flex;
    gap: 8px;
    align-items: center;
  }
}
</style>
