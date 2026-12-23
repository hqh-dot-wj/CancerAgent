<script setup lang="ts">
import { ElAside, ElContainer, ElHeader } from 'element-plus';
import { computed, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { RouterView, useRoute } from 'vue-router';
import StatusTag from '@/components/common/StatusTag.vue';
import { useSessionStore } from '@/stores/session';
import SideMenu from './SideMenu.vue';
import UserMenu from './UserMenu.vue';

/** 外壳：左侧菜单，顶部栏（所属的发布者、用户菜单），内容区。页面自己用 PageHeader 写标题 */
const { t } = useI18n();
const route = useRoute();
const session = useSessionStore();
const publisher = computed(() => session.me?.publisher ?? null);
const main = ref<HTMLElement>();

// 滚动的是内容区，不是窗口：换页面时自己滚回顶部
watch(
  () => route.path,
  () => {
    if (main.value) {
      main.value.scrollTop = 0;
    }
  },
);
</script>

<template>
  <ElContainer class="app-layout">
    <ElAside class="app-layout__aside" width="208px">
      <div class="app-layout__brand">{{ t('app.name') }}</div>
      <SideMenu />
    </ElAside>
    <ElContainer direction="vertical" class="app-layout__body">
      <ElHeader class="app-layout__header" height="56px">
        <div v-if="publisher" class="app-layout__publisher">
          <span class="app-layout__publisher-name">{{ publisher.display_name }}</span>
          <StatusTag
            v-if="publisher.status === 'disabled'"
            :label="t('publishers.status.disabled')"
          />
        </div>
        <UserMenu />
      </ElHeader>
      <main ref="main" class="app-layout__main">
        <!-- 换到另一个包、另一个版本时整页重新建，页面里的路由参数就不会中途变 -->
        <RouterView v-slot="{ Component, route: current }">
          <component :is="Component" :key="current.path" />
        </RouterView>
      </main>
    </ElContainer>
  </ElContainer>
</template>

<style scoped lang="scss">
.app-layout {
  height: 100%;

  &__aside {
    display: flex;
    flex-direction: column;
    background: var(--ap-bg-surface);
    border-right: 1px solid var(--ap-border-color);
  }

  &__brand {
    display: flex;
    flex: none;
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
    gap: 12px;
    align-items: center;
    justify-content: flex-end;
    background: var(--ap-bg-surface);
    border-bottom: 1px solid var(--ap-border-color);
  }

  &__publisher {
    display: flex;
    gap: 8px;
    align-items: center;
    min-width: 0;
    margin-right: auto;
  }

  &__publisher-name {
    overflow: hidden;
    text-overflow: ellipsis;
    font-size: 14px;
    color: var(--ap-text-secondary);
    white-space: nowrap;
  }

  &__main {
    flex: 1;
    min-height: 0;
    padding: 20px 24px;
    overflow: auto;
    background: var(--ap-bg-page);
  }
}
</style>
