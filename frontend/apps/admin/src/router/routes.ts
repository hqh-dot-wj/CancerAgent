import { filterMenuRoutes, firstMenuPath } from '@agent-platform/auth';
import type { RouteRecordRaw } from 'vue-router';
import { useSessionStore } from '@/stores/session';

export const ROUTE_NAMES = {
  login: 'Login',
  password: 'Password',
  forbidden: 'Forbidden',
  notFound: 'NotFound',
  home: 'Home',
  users: 'IamUsers',
  groups: 'IamGroups',
  roles: 'IamRoles',
  audit: 'Audit',
} as const;

/**
 * 左侧菜单 = AdminLayout 的子路由。新增页面时配 meta.perm（进入需要的权限码）与 meta.i18nKey（菜单名），
 * routes.test.ts 会检查每个页面都声明了权限。
 */
export const menuRoutes: RouteRecordRaw[] = [
  {
    path: 'iam',
    // 直接访问分组路径时交给首页挑第一个有权限的页面
    redirect: '/',
    meta: { i18nKey: 'menus.iam', icon: 'iam' },
    children: [
      {
        path: 'users',
        name: ROUTE_NAMES.users,
        component: () => import('@/views/iam/UsersView.vue'),
        meta: { perm: 'iam.user.read', i18nKey: 'menus.users' },
      },
      {
        path: 'groups',
        name: ROUTE_NAMES.groups,
        component: () => import('@/views/iam/GroupsView.vue'),
        meta: { perm: 'iam.group.read', i18nKey: 'menus.groups' },
      },
      {
        path: 'roles',
        name: ROUTE_NAMES.roles,
        component: () => import('@/views/iam/RolesView.vue'),
        meta: { perm: 'iam.role.read', i18nKey: 'menus.roles' },
      },
    ],
  },
  {
    path: 'audit',
    name: ROUTE_NAMES.audit,
    component: () => import('@/views/audit/AuditView.vue'),
    meta: { perm: 'audit.log.read', i18nKey: 'menus.audit', icon: 'audit' },
  },
];

/** 首页：跳到第一个有权限的菜单页；一个都没有时留在首页显示「暂无可用功能」 */
export function redirectToFirstMenu(): string | true {
  const session = useSessionStore();
  const visible = filterMenuRoutes(menuRoutes, (code) => session.has(code));
  return firstMenuPath(visible, '/') ?? true;
}

export const routes: RouteRecordRaw[] = [
  {
    path: '/login',
    name: ROUTE_NAMES.login,
    component: () => import('@/views/auth/LoginView.vue'),
    meta: { public: true, i18nKey: 'auth.login' },
  },
  {
    path: '/password',
    name: ROUTE_NAMES.password,
    component: () => import('@/views/auth/PasswordView.vue'),
    meta: { i18nKey: 'auth.changePassword' },
  },
  {
    path: '/403',
    name: ROUTE_NAMES.forbidden,
    component: () => import('@/views/error/ForbiddenView.vue'),
    meta: { public: true, i18nKey: 'errorPage.forbidden' },
  },
  {
    path: '/',
    component: () => import('@/layouts/AdminLayout.vue'),
    children: [
      {
        path: '',
        name: ROUTE_NAMES.home,
        component: () => import('@/views/HomeView.vue'),
        beforeEnter: redirectToFirstMenu,
        meta: { hidden: true },
      },
      ...menuRoutes,
    ],
  },
  {
    path: '/:pathMatch(.*)*',
    name: ROUTE_NAMES.notFound,
    component: () => import('@/views/error/NotFoundView.vue'),
    meta: { public: true, i18nKey: 'errorPage.notFound' },
  },
];
