import './styles/tailwind.css';
import './styles/index.scss';
import { createPinia } from 'pinia';
import { createApp } from 'vue';
import App from './App.vue';
import { loadRuntimeConfig } from './config';
import { setupAuth } from './plugins/auth';
import { useElementPlus } from './plugins/elementPlus';
import { useI18nPlugin } from './plugins/i18n';
import { router } from './router';
import { useAppStore } from './stores/app';

async function bootstrap(): Promise<void> {
  const app = createApp(App);
  const pinia = createPinia();

  app.use(pinia);
  useI18nPlugin(app);
  useElementPlus(app);

  // 先确定语言等运行时配置，首屏标题与页面文案才对得上
  const config = await loadRuntimeConfig();
  useAppStore(pinia).initFromConfig(config);

  // 守卫必须在 app.use(router) 触发首次导航之前装好
  setupAuth(app, pinia, router);
  app.use(router);

  await router.isReady();
  app.mount('#app');
}

void bootstrap();
