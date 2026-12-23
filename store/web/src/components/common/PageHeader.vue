<script setup lang="ts">
import { useI18n } from 'vue-i18n';
import { RouterLink } from 'vue-router';
import type { Crumb } from './types';

/**
 * 页头：只有标题；详情页上面一行是面包屑（上级页面），页面级的操作放 actions 插槽，靠右。
 */
withDefaults(
  defineProps<{
    title: string;
    crumbs?: readonly Crumb[];
  }>(),
  { crumbs: () => [] },
);

defineSlots<{
  actions?: () => unknown;
}>();

const { t } = useI18n();
</script>

<template>
  <header class="page-header">
    <nav v-if="crumbs.length > 0" class="page-header__crumbs" :aria-label="t('common.breadcrumb')">
      <template v-for="(crumb, index) in crumbs" :key="crumb.label">
        <span v-if="index > 0" aria-hidden="true">/</span>
        <RouterLink class="page-header__crumb" :to="crumb.to">{{ crumb.label }}</RouterLink>
      </template>
    </nav>
    <div class="page-header__row">
      <h1 class="page-header__title">{{ title }}</h1>
      <div v-if="$slots.actions" class="page-header__actions">
        <slot name="actions" />
      </div>
    </div>
  </header>
</template>

<style scoped lang="scss">
.page-header {
  margin-bottom: 16px;

  &__crumbs {
    display: flex;
    flex-wrap: wrap;
    gap: 6px;
    margin-bottom: 4px;
    font-size: 13px;
    line-height: 20px;
    color: var(--ap-text-secondary);
  }

  &__crumb {
    color: inherit;
    overflow-wrap: anywhere;
    text-decoration: none;

    &:hover {
      color: var(--el-color-primary);
    }

    &:focus-visible {
      outline: 2px solid var(--el-color-primary);
      outline-offset: 2px;
    }
  }

  &__row {
    display: flex;
    gap: 16px;
    align-items: center;
    justify-content: space-between;
    min-height: 32px;
  }

  &__title {
    min-width: 0;
    margin: 0;
    font-size: 18px;
    font-weight: 600;
    line-height: 1.4;
    color: var(--ap-text-primary);
    overflow-wrap: anywhere;
  }

  &__actions {
    display: flex;
    flex: none;
    gap: 8px;
    align-items: center;

    // 间距由 gap 给，去掉 Element Plus 相邻按钮的左边距
    :deep(.el-button + .el-button) {
      margin-left: 0;
    }
  }
}
</style>
