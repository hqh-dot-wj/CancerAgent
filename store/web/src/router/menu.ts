import {
  Box,
  Checked,
  Connection,
  Key,
  OfficeBuilding,
  Upload,
  User,
  UserFilled,
} from '@element-plus/icons-vue';
import type { Component } from 'vue';
import type { RouteLocationNormalizedLoaded } from 'vue-router';
import type { Me } from '@/api/types';
import { canAccess } from './access';
import { menuRoutes, ROUTE_NAMES } from './routes';

export interface MenuItem {
  /** 路由名，也是高亮用的标识 */
  name: string;
  path: string;
  titleKey: string;
  icon: Component | undefined;
}

const ICONS: Readonly<Record<string, Component>> = {
  [ROUTE_NAMES.reviews]: Checked,
  [ROUTE_NAMES.packages]: Box,
  [ROUTE_NAMES.upload]: Upload,
  [ROUTE_NAMES.namespaces]: Connection,
  [ROUTE_NAMES.members]: User,
  [ROUTE_NAMES.publishers]: OfficeBuilding,
  [ROUTE_NAMES.accounts]: UserFilled,
  [ROUTE_NAMES.signing]: Key,
};

/** 这个人能看到的菜单 */
export function menuFor(me: Me | null): MenuItem[] {
  return menuRoutes
    .filter((route) => me !== null && canAccess(me, route.meta?.access))
    .map((route) => ({
      name: String(route.name),
      path: `/${route.path}`,
      titleKey: route.meta?.titleKey ?? '',
      icon: ICONS[String(route.name)],
    }));
}

/** 当前页对应的菜单项：详情页高亮所属的列表 */
export function activeMenu(route: RouteLocationNormalizedLoaded): string {
  return route.meta.menu ?? String(route.name ?? '');
}
