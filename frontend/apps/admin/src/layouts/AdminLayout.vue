<script setup lang="ts">
import { ElAside, ElContainer, ElHeader, ElMain } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import { RouterView, useRoute } from 'vue-router';
import AdminSideMenu from './AdminSideMenu.vue';
import AdminUserMenu from './AdminUserMenu.vue';

/**
 * 管理后台外壳：左侧菜单 + 顶部栏（右侧用户下拉）+ 内容区。页面自己用 PageHeader 写标题。
 * 路由写了 meta.fullHeight 的页面（如智能体详情）占满内容区：主区去掉内边距和滚动，由页面自己管。
 */
defineOptions({ name: 'AdminLayout' });

const { t } = useI18n();
const route = useRoute();
const fullHeight = computed(() => route.meta.fullHeight === true);
</script>

<template>
  <ElContainer class="admin-layout">
    <ElAside class="admin-layout__aside" width="220px">
      <div class="admin-layout__brand">{{ t('app.name') }}</div>
      <AdminSideMenu />
    </ElAside>
    <ElContainer direction="vertical" class="admin-layout__body">
      <ElHeader class="admin-layout__header" height="56px">
        <AdminUserMenu />
      </ElHeader>
      <ElMain class="admin-layout__main" :class="{ 'is-full-height': fullHeight }">
        <RouterView />
      </ElMain>
    </ElContainer>
  </ElContainer>
</template>

<style scoped lang="scss">
.admin-layout {
  height: 100%;

  &__aside {
    display: flex;
    flex-direction: column;
    background: var(--ap-bg-surface);
    border-right: 1px solid var(--ap-border-color);
  }

  &__brand {
    display: flex;
    align-items: center;
    height: 56px;
    padding: 0 20px;
    font-size: 15px;
    font-weight: 600;
    color: var(--ap-text-primary);
    white-space: nowrap;
    border-bottom: 1px solid var(--ap-border-color);
  }

  &__body {
    min-width: 0;
  }

  &__header {
    display: flex;
    align-items: center;
    justify-content: flex-end;
    background: var(--ap-bg-surface);
    border-bottom: 1px solid var(--ap-border-color);
  }

  &__main {
    padding: 20px 24px;
    background: var(--ap-bg-page);

    &.is-full-height {
      padding: 0;
      overflow: hidden;
    }
  }
}
</style>
