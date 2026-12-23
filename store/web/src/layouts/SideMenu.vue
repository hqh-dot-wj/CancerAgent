<script setup lang="ts">
import { ElIcon } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import { RouterLink, useRoute } from 'vue-router';
import { activeMenu, menuFor } from '@/router/menu';
import { useSessionStore } from '@/stores/session';

/**
 * 左侧菜单，按当前登录人的身份显示。每一项就是一个链接，外观取 ElMenu 的变量：
 * ElMenu 的菜单项里没有链接，键盘到不了
 */
const { t } = useI18n();
const route = useRoute();
const session = useSessionStore();
const items = computed(() => menuFor(session.me));
const active = computed(() => activeMenu(route));

/** 高亮的那一项：在它自己的页面上是 page，在下级的详情页上只说是所属的这一项 */
function currentOf(name: string): 'page' | 'true' | undefined {
  if (name !== active.value) {
    return undefined;
  }
  return name === route.name ? 'page' : 'true';
}
</script>

<template>
  <nav class="side-menu" :aria-label="t('common.mainMenu')">
    <RouterLink
      v-for="item in items"
      :key="item.name"
      class="side-menu__item"
      :to="item.path"
      :aria-current="currentOf(item.name)"
    >
      <ElIcon v-if="item.icon" class="side-menu__icon"><component :is="item.icon" /></ElIcon>
      <span>{{ t(item.titleKey) }}</span>
    </RouterLink>
  </nav>
</template>

<style scoped lang="scss">
.side-menu {
  &__item {
    display: flex;
    align-items: center;
    height: var(--el-menu-item-height);
    padding: 0 var(--el-menu-base-level-padding);
    font-size: var(--el-menu-item-font-size);
    line-height: var(--el-menu-item-height);
    color: var(--el-menu-text-color);
    white-space: nowrap;
    text-decoration: none;
    transition:
      background-color var(--el-transition-duration),
      color var(--el-transition-duration);

    &:hover {
      background-color: var(--el-menu-hover-bg-color);
    }

    &:focus-visible {
      outline: 2px solid var(--el-color-primary);
      outline-offset: -2px;
    }

    &[aria-current] {
      color: var(--el-menu-active-color);
    }
  }

  &__icon {
    width: var(--el-menu-icon-width);
    margin-right: 5px;
    font-size: 18px;
  }
}
</style>
