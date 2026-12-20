import './styles/tailwind.css';
import './styles/index.scss';
import { createPinia } from 'pinia';
import { createApp } from 'vue';
import App from './App.vue';
import { useI18nPlugin } from './plugins/i18n';
import { router } from './router';

async function bootstrap(): Promise<void> {
  const app = createApp(App);
  app.use(createPinia());
  app.use(router);
  useI18nPlugin(app);
  await router.isReady();
  app.mount('#app');
}

void bootstrap();
