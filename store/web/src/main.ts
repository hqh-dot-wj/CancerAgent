import './styles/tailwind.css';
import 'element-plus/dist/index.css';
import 'element-plus/theme-chalk/dark/css-vars.css';
import './styles/index.scss';
import { createPinia } from 'pinia';
import { createApp } from 'vue';
import App from './App.vue';
import { loadRuntimeConfig } from './config';
import { setI18nLocale, useI18nPlugin } from './plugins/i18n';
import { applyTheme } from './plugins/theme';
import { router } from './router';
import { installGuard, watchAccess } from './router/guard';
import { reloadOnce } from './router/recovery';
import { useSessionStore } from './stores/session';
import StartupFailureView from './views/error/StartupFailureView.vue';

async function bootstrap(): Promise<void> {
  const app = createApp(App);
  const pinia = createPinia();
  app.use(pinia);
  useI18nPlugin(app);

  // 先定语言和主题，首屏的标题、颜色才对得上
  const config = await loadRuntimeConfig();
  setI18nLocale(config.locale);
  applyTheme(config.theme);

  // 守卫要赶在 app.use(router) 触发第一次导航之前装好
  installGuard(router, () => useSessionStore(pinia));
  watchAccess(router, useSessionStore(pinia));
  app.use(router);

  await router.isReady();
  app.mount('#app');
}

bootstrap().catch((error: unknown) => {
  if (reloadOnce(error)) {
    return;
  }
  console.error(error);
  const app = createApp(StartupFailureView);
  useI18nPlugin(app);
  app.mount('#app');
});
