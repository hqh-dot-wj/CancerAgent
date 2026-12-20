import { describe, expect, it } from 'vitest';
import type { RouteRecordRaw } from 'vue-router';
import { filterMenuRoutes, firstMenuPath, joinRoutePath } from './menu';

const Page = { render: () => null };

const routes: RouteRecordRaw[] = [
  { path: '', name: 'home', component: Page, meta: { hidden: true } },
  {
    path: 'iam',
    name: 'iam',
    redirect: '/',
    meta: { i18nKey: 'menus.iam' },
    children: [
      { path: 'users', name: 'users', component: Page, meta: { perm: 'iam.user.read' } },
      { path: 'groups', name: 'groups', component: Page, meta: { perm: 'iam.group.read' } },
      { path: 'roles', name: 'roles', component: Page, meta: { perm: 'iam.role.read' } },
    ],
  },
  { path: 'audit', name: 'audit', component: Page, meta: { perm: 'audit.log.read' } },
  { path: 'help', name: 'help', component: Page },
];

function names(list: readonly RouteRecordRaw[]): unknown[] {
  return list.map((route) =>
    route.children ? { [String(route.name)]: names(route.children) } : route.name,
  );
}

const allow =
  (...codes: string[]) =>
  (code: string) =>
    codes.includes(code);

describe('filterMenuRoutes', () => {
  it('keeps only permitted leaves and drops hidden entries', () => {
    const visible = filterMenuRoutes(routes, allow('iam.user.read', 'iam.role.read'));
    expect(names(visible)).toEqual([{ iam: ['users', 'roles'] }, 'help']);
  });

  it('drops groups without visible children', () => {
    const visible = filterMenuRoutes(routes, allow('audit.log.read'));
    expect(names(visible)).toEqual(['audit', 'help']);
  });

  it('shows everything for a super admin', () => {
    const visible = filterMenuRoutes(routes, () => true);
    expect(names(visible)).toEqual([{ iam: ['users', 'groups', 'roles'] }, 'audit', 'help']);
  });

  it('respects a permission on the group itself', () => {
    const guarded: RouteRecordRaw[] = [
      {
        path: 'iam',
        meta: { perm: 'iam.admin' },
        children: [{ path: 'users', name: 'users', component: Page }],
      },
    ];
    expect(filterMenuRoutes(guarded, allow())).toEqual([]);
    expect(names(filterMenuRoutes(guarded, allow('iam.admin')))).toEqual([
      { undefined: ['users'] },
    ]);
  });

  it('does not mutate the input', () => {
    const before = JSON.stringify(names(routes));
    filterMenuRoutes(routes, allow());
    expect(JSON.stringify(names(routes))).toBe(before);
    expect(routes[1]?.children).toHaveLength(3);
  });
});

describe('joinRoutePath / firstMenuPath', () => {
  it('joins relative and absolute paths', () => {
    expect(joinRoutePath('/', 'iam')).toBe('/iam');
    expect(joinRoutePath('/iam', 'users')).toBe('/iam/users');
    expect(joinRoutePath('/iam/', 'users')).toBe('/iam/users');
    expect(joinRoutePath('/iam', '/audit')).toBe('/audit');
    expect(joinRoutePath('/iam', '')).toBe('/iam');
    expect(joinRoutePath('', '')).toBe('/');
  });

  it('finds the first visible leaf', () => {
    const visible = filterMenuRoutes(routes, allow('iam.group.read', 'audit.log.read'));
    expect(firstMenuPath(visible, '/')).toBe('/iam/groups');
    expect(firstMenuPath(filterMenuRoutes(routes, allow('audit.log.read')), '/')).toBe('/audit');
  });

  it('returns undefined for an empty tree', () => {
    expect(firstMenuPath([], '/')).toBeUndefined();
  });
});
