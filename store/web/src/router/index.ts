import { createRouter, createWebHashHistory, createWebHistory } from 'vue-router';
import { i18n } from '@/plugins/i18n';
import { installRecovery } from './recovery';
import { routes } from './routes';

function resolveHistory() {
  const base = import.meta.env.BASE_URL || '/';
  const hash = (import.meta.env.VITE_ROUTER_HISTORY || 'h5').startsWith('hash');
  return hash ? createWebHashHistory(base) : createWebHistory(base);
}

export const router = createRouter({ history: resolveHistory(), routes });

installRecovery(router);

router.afterEach((to) => {
  const { t } = i18n.global;
  const app = t('app.name');
  document.title = to.meta.titleKey ? `${t(to.meta.titleKey)} - ${app}` : app;
});
