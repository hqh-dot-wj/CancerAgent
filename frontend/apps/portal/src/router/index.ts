import { createRouter, createWebHashHistory, createWebHistory, type RouteMeta } from 'vue-router';
import { i18n } from '@/plugins/i18n';
import { routes } from './routes';

function resolveHistory() {
  const mode = import.meta.env.VITE_ROUTER_HISTORY || 'h5';
  const base = import.meta.env.BASE_URL || '/';
  return mode.startsWith('hash') ? createWebHashHistory(base) : createWebHistory(base);
}

/** 登录守卫由 plugins/auth.ts 的 setupAuth 安装（须在 app.use(router) 之前） */
export const router = createRouter({
  history: resolveHistory(),
  routes,
  scrollBehavior: () => ({ top: 0 }),
});

/** 浏览器标签页标题：「页面名 - 应用名」，没有页面名时只写应用名 */
export function pageTitle(meta: Pick<RouteMeta, 'i18nKey'>): string {
  const { t } = i18n.global;
  const app = t('portal.title');
  return meta.i18nKey ? `${t(meta.i18nKey)} - ${app}` : app;
}

router.afterEach((to) => {
  document.title = pageTitle(to.meta);
});
