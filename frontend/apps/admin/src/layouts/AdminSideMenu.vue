<script setup lang="ts">
import { ElIcon, ElMenu, ElMenuItem, ElSubMenu } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import { useRoute } from 'vue-router';
import { activeMenuPath, useMenu } from '@/router/menu';

/** 左侧菜单：按当前登录人的权限过滤（routes.ts 的 menuRoutes），分组默认展开 */
const { t } = useI18n();
const route = useRoute();
const menu = useMenu();

const active = computed(() => activeMenuPath(route, menu.value));
const groups = computed(() =>
  menu.value.filter((item) => item.children.length > 0).map((item) => item.path),
);
</script>

<template>
  <ElMenu :default-active="active" :default-openeds="groups" router class="side-menu">
    <template v-for="item in menu" :key="item.path">
      <ElSubMenu v-if="item.children.length > 0" :index="item.path">
        <template #title>
          <ElIcon v-if="item.icon"><component :is="item.icon" /></ElIcon>
          <span>{{ t(item.titleKey) }}</span>
        </template>
        <ElMenuItem v-for="child in item.children" :key="child.path" :index="child.path">
          {{ t(child.titleKey) }}
        </ElMenuItem>
      </ElSubMenu>
      <ElMenuItem v-else :index="item.path">
        <ElIcon v-if="item.icon"><component :is="item.icon" /></ElIcon>
        <span>{{ t(item.titleKey) }}</span>
      </ElMenuItem>
    </template>
  </ElMenu>
</template>

<style scoped lang="scss">
.side-menu {
  border-right: none;
}
</style>
