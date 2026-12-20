import messages from '@intlify/unplugin-vue-i18n/messages';
import type { App } from 'vue';
import { createI18n } from 'vue-i18n';

export type PortalLocale = 'zh-CN' | 'en';

export const i18n = createI18n({
  legacy: false,
  locale: 'zh-CN',
  fallbackLocale: 'zh-CN',
  messages,
});

export function setPortalLocale(locale: PortalLocale): void {
  i18n.global.locale.value = locale;
  document.documentElement.lang = locale;
}

export function useI18nPlugin(app: App): void {
  app.use(i18n);
}
