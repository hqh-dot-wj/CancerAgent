import type { RouteRecordRaw } from 'vue-router';

export const ROUTE_NAMES = {
  login: 'Login',
  password: 'Password',
  home: 'PortalHome',
} as const;

/**
 * 登录页公开；其余页面要登录（守卫见 plugins/auth.ts），待改密时只能进改密页。
 * meta.i18nKey 是浏览器标签页标题。
 */
export const routes: RouteRecordRaw[] = [
  {
    path: '/login',
    name: ROUTE_NAMES.login,
    component: () => import('@/views/LoginView.vue'),
    meta: { public: true, i18nKey: 'auth.login' },
  },
  {
    path: '/',
    component: () => import('@/layouts/PortalLayout.vue'),
    children: [
      {
        path: '',
        name: ROUTE_NAMES.home,
        component: () => import('@/views/HomeView.vue'),
      },
      {
        path: 'password',
        name: ROUTE_NAMES.password,
        component: () => import('@/views/PasswordView.vue'),
        meta: { i18nKey: 'auth.changePassword' },
      },
    ],
  },
  // 前台没有 404 页：未知地址回首页
  { path: '/:pathMatch(.*)*', redirect: '/' },
];
