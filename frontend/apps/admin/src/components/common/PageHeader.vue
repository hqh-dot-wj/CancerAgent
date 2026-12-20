<script setup lang="ts">
/**
 * 页头：只有标题，不写复述标题的说明句、不加眉标。
 * 页面级主操作（如「新建用户」）放 actions 插槽，靠右。
 * @example <PageHeader :title="t('menus.users')"><template #actions>…</template></PageHeader>
 */
defineProps<{
  /** 页面标题，与菜单名一致 */
  title: string;
}>();

defineSlots<{
  /** 页面级主操作，靠右 */
  actions?: () => unknown;
}>();
</script>

<template>
  <header class="page-header">
    <h1 class="page-header__title">{{ title }}</h1>
    <div v-if="$slots.actions" class="page-header__actions">
      <slot name="actions" />
    </div>
  </header>
</template>

<style scoped lang="scss">
.page-header {
  display: flex;
  gap: 12px;
  align-items: center;
  justify-content: space-between;
  min-height: 32px;
  margin-bottom: 16px;

  &__title {
    margin: 0;
    font-size: 18px;
    font-weight: 600;
    line-height: 1.4;
    color: var(--ap-text-primary);
  }

  &__actions {
    display: flex;
    gap: 8px;
    align-items: center;
  }
}
</style>
