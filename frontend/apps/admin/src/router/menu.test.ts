import { describe, expect, it } from 'vitest';
import type { RouteLocationNormalizedLoaded, RouteRecordNormalized } from 'vue-router';
import { activeMenuPath, type MenuItem } from './menu';

const MENU: MenuItem[] = [
  { path: '/knowledge', titleKey: 'menus.knowledge', children: [] },
  {
    path: '/iam',
    titleKey: 'menus.iam',
    children: [{ path: '/iam/users', titleKey: 'menus.users', children: [] }],
  },
];

function routeAt(
  path: string,
  matched: string[],
  activeMenu?: string,
): RouteLocationNormalizedLoaded {
  return {
    path,
    meta: activeMenu === undefined ? {} : { activeMenu },
    matched: matched.map((p) => ({ path: p }) as RouteRecordNormalized),
  } as unknown as RouteLocationNormalizedLoaded;
}

describe('activeMenuPath', () => {
  it('highlights the deepest matched menu page', () => {
    expect(activeMenuPath(routeAt('/iam/users', ['/', '/iam', '/iam/users']), MENU)).toBe(
      '/iam/users',
    );
  });

  it('uses meta.activeMenu for pages outside the menu', () => {
    const detail = routeAt('/knowledge/kb-1', ['/', '/knowledge/:kbId'], '/knowledge');
    expect(activeMenuPath(detail, MENU)).toBe('/knowledge');
  });

  it('ignores meta.activeMenu when that menu page is hidden from the viewer', () => {
    const detail = routeAt('/knowledge/kb-1', ['/', '/knowledge/:kbId'], '/models/list');
    expect(activeMenuPath(detail, MENU)).toBe('/knowledge/kb-1');
  });
});
