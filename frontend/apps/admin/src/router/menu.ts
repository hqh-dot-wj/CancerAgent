import { filterMenuRoutes, joinRoutePath } from '@agent-platform/auth';
import { Collection, Cpu, Document, MagicStick, Tools, User } from '@element-plus/icons-vue';
import { type Component, computed, type ComputedRef } from 'vue';
import type { RouteLocationNormalizedLoaded, RouteRecordRaw } from 'vue-router';
import { useSessionStore } from '@/stores/session';
import { useToolStore } from '@/stores/toolStore';
import { menuRoutes, TOOL_STORE_PATH } from './routes';

export interface MenuItem {
  /** 完整路径，同时作为 ElMenu 的 index */
  path: string;
  titleKey: string;
  icon?: Component;
  children: MenuItem[];
}

/** meta.icon → 图标组件（只有一级菜单带图标） */
const MENU_ICONS: Readonly<Record<string, Component>> = {
  knowledge: Collection,
  agents: MagicStick,
  models: Cpu,
  tools: Tools,
  iam: User,
  audit: Document,
};

function toMenuItems(routes: readonly RouteRecordRaw[], parent: string): MenuItem[] {
  return routes.map((route) => {
    const path = joinRoutePath(parent, route.path);
    return {
      path,
      titleKey: route.meta?.i18nKey ?? '',
      icon: route.meta?.icon ? MENU_ICONS[route.meta.icon] : undefined,
      children: toMenuItems(route.children ?? [], path),
    };
  });
}

function withoutPath(items: readonly MenuItem[], path: string): MenuItem[] {
  return items
    .filter((item) => item.path !== path)
    .map((item) => ({ ...item, children: withoutPath(item.children, path) }));
}

function collectPaths(items: readonly MenuItem[], out = new Set<string>()): Set<string> {
  for (const item of items) {
    out.add(item.path);
    collectPaths(item.children, out);
  }
  return out;
}

/**
 * 当前登录人可见的菜单；权限变化（焦点刷新、收到 403）后自动更新。
 * 「仓库」要等知道平台启用了仓库才显示（store-v1.md 12.1）。
 */
export function useMenu(): ComputedRef<MenuItem[]> {
  const session = useSessionStore();
  const toolStore = useToolStore();
  return computed(() => {
    const items = toMenuItems(
      filterMenuRoutes(menuRoutes, (code) => session.has(code)),
      '/',
    );
    return toolStore.enabled ? items : withoutPath(items, TOOL_STORE_PATH);
  });
}

/**
 * 当前路由对应的菜单项：路由写了 meta.activeMenu（不进菜单的详情页）就用它；
 * 否则取匹配链上最深的一个菜单路径（详情等子页面也高亮所属菜单）。
 */
export function activeMenuPath(
  route: RouteLocationNormalizedLoaded,
  items: readonly MenuItem[],
): string {
  const paths = collectPaths(items);
  const forced = route.meta.activeMenu;
  if (forced !== undefined && paths.has(forced)) {
    return forced;
  }
  const matched = [...route.matched].reverse().find((record) => paths.has(record.path));
  return matched?.path ?? route.path;
}
