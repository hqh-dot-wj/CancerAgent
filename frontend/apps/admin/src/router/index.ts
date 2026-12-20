import { createRouter, createWebHashHistory, createWebHistory } from 'vue-router';
import { i18n } from '@/plugins/i18n';
import { routes } from './routes';

function resolveHistory() {
  const mode = import.meta.env.VITE_ROUTER_HISTORY || 'h5';
  const base = import.meta.env.BASE_URL || '/';
  return mode.startsWith('hash') ? createWebHashHistory(base) : createWebHistory(base);
}

/** 登录与权限守卫由 plugins/auth.ts 的 setupAuth 安装（须在 app.use(router) 之前） */
export const router = createRouter({
  history: resolveHistory(),
  routes,
  scrollBehavior: () => ({ top: 0 }),
});

router.afterEach((to) => {
  const { t } = i18n.global;
  const app = t('app.title');
  document.title = to.meta.i18nKey ? `${t(to.meta.i18nKey)} - ${app}` : app;
});
