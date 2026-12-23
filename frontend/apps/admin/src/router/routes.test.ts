import { filterMenuRoutes, joinRoutePath, type SessionMe } from '@agent-platform/auth';
import { createPinia, setActivePinia } from 'pinia';
import { beforeEach, describe, expect, it } from 'vitest';
import type { RouteRecordRaw } from 'vue-router';
import { useSessionStore } from '@/stores/session';
import { menuRoutes, redirectToFirstMenu, ROUTE_NAMES, routes } from './routes';

/**
 * 只要求登录、不需要权限码的页面。往这里加名字之前先确认：这个页面真的所有登录用户都能进吗？
 * 其余页面必须写 meta.perm（进入所需权限码）或 meta.public（不登录也能进）。
 */
const LOGIN_ONLY = new Set<string>([
  ROUTE_NAMES.home,
  ROUTE_NAMES.password,
  // 知识库按授权可见：列表由后端过滤，详情无权时返回 404（docs/design/admin-knowledge-v1.md 第 2 节）
  ROUTE_NAMES.knowledgeList,
  ROUTE_NAMES.knowledgeDetail,
  // 智能体同样按授权可见：列表由后端过滤，详情无权时返回 404（docs/design/admin-agent-v1.md 第 1.1 节）
  ROUTE_NAMES.agentList,
  ROUTE_NAMES.agentDetail,
]);
const PUBLIC_PAGES = [ROUTE_NAMES.login, ROUTE_NAMES.forbidden, ROUTE_NAMES.notFound];
const PERMISSION_CODE = /^[a-z_]+(\.[a-z_]+)+$/;

interface Leaf {
  path: string;
  route: RouteRecordRaw;
}

function collectLeaves(list: readonly RouteRecordRaw[], parent = ''): Leaf[] {
  return list.flatMap((route) => {
    const path = joinRoutePath(parent, route.path);
    return route.children?.length ? collectLeaves(route.children, path) : [{ path, route }];
  });
}

function signIn(overrides: Partial<SessionMe>): void {
  const session = useSessionStore();
  session.me = {
    user: { id: 'u1', username: 'alice', display_name: 'Alice', email: null },
    permissions: [],
    is_super_admin: false,
    must_change_password: false,
    password_policy: { min_length: 15, max_length: 128 },
    ...overrides,
  };
}

const leaves = collectLeaves(routes);

describe('admin routes', () => {
  it.each(leaves.map((leaf) => [leaf.path, leaf.route] as const))(
    '%s declares who can enter (meta.perm / meta.public / login-only)',
    (_path, route) => {
      const meta = route.meta ?? {};
      const declared =
        typeof meta.perm === 'string' || meta.public === true || LOGIN_ONLY.has(String(route.name));
      expect(declared).toBe(true);
    },
  );

  it('only login, 403 and 404 are public', () => {
    const publicNames = leaves.filter((leaf) => leaf.route.meta?.public).map((l) => l.route.name);
    expect(publicNames.sort()).toEqual([...PUBLIC_PAGES].sort());
  });

  it('permission codes look like module.object.action', () => {
    for (const { path, route } of leaves) {
      const perm = route.meta?.perm;
      if (perm !== undefined) {
        expect(perm, path).toMatch(PERMISSION_CODE);
      }
    }
  });

  it('every page has a unique name', () => {
    const names = leaves.map((leaf) => leaf.route.name);
    expect(names.every((name) => typeof name === 'string' && name.length > 0)).toBe(true);
    expect(new Set(names).size).toBe(names.length);
  });

  it('matches the page tables in iam-v1.md 6.2, admin-knowledge-v1.md 2 and admin-agent-v1.md 1.1', () => {
    const table = Object.fromEntries(leaves.map((leaf) => [leaf.path, leaf.route.meta?.perm]));
    expect(table).toMatchObject({
      '/iam/users': 'iam.user.read',
      '/iam/groups': 'iam.group.read',
      '/iam/roles': 'iam.role.read',
      '/audit': 'audit.log.read',
      '/models/providers': 'model.manage',
      '/models/list': 'model.read',
      '/models/spaces': 'model.read',
      '/models/routes': 'model.read',
      '/models/usage': 'model.read',
    });
    expect(table['/password']).toBeUndefined();
    expect(table['/knowledge']).toBeUndefined();
    expect(table['/knowledge/:kbId']).toBeUndefined();
    expect(table['/agents']).toBeUndefined();
    expect(table['/agents/:agentId']).toBeUndefined();
  });

  it('lets only the agent detail page take the whole content area', () => {
    const full = leaves.filter((leaf) => leaf.route.meta?.fullHeight).map((leaf) => leaf.path);
    expect(full).toEqual(['/agents/:agentId']);
  });

  it('highlights the list menu on detail pages outside the menu', () => {
    const hidden = leaves.filter((leaf) => leaf.route.meta?.activeMenu);
    expect(
      Object.fromEntries(hidden.map((leaf) => [leaf.path, leaf.route.meta?.activeMenu])),
    ).toEqual({
      '/knowledge/:kbId': '/knowledge',
      '/agents/:agentId': '/agents',
      '/tools/:toolId': '/tools/list',
      '/tools/store/:namespace/:name': '/tools/store',
    });
  });

  it('menu entries have titles', () => {
    for (const { path, route } of collectLeaves(menuRoutes, '/')) {
      expect(route.meta?.i18nKey, path).toMatch(/^menus\./);
    }
  });
});

describe('menu and home redirect', () => {
  beforeEach(() => {
    setActivePinia(createPinia());
  });

  it('filters the menu by permission', () => {
    signIn({ permissions: ['iam.role.read', 'audit.log.read'] });
    const session = useSessionStore();
    const visible = filterMenuRoutes(menuRoutes, (code) => session.has(code));
    expect(collectLeaves(visible, '/').map((leaf) => leaf.path)).toEqual([
      '/knowledge',
      '/agents',
      '/iam/roles',
      '/audit',
    ]);
  });

  it('hides the providers page from model readers', () => {
    signIn({ permissions: ['model.read'] });
    const session = useSessionStore();
    const visible = filterMenuRoutes(menuRoutes, (code) => session.has(code));
    expect(collectLeaves(visible, '/').map((leaf) => leaf.path)).toEqual([
      '/knowledge',
      '/agents',
      '/models/list',
      '/models/spaces',
      '/models/routes',
      '/models/usage',
    ]);
  });

  it('sends everyone home to the knowledge list, the first page open to all', () => {
    signIn({ permissions: [] });
    expect(redirectToFirstMenu()).toBe('/knowledge');
    signIn({ is_super_admin: true });
    expect(redirectToFirstMenu()).toBe('/knowledge');
  });
});
