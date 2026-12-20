import { defineStore } from 'pinia';
import { ref } from 'vue';
import { type AppLocale, setI18nLocale } from '@/plugins/i18n';

export const useAppStore = defineStore('admin-app', () => {
  const locale = ref<AppLocale>('zh-CN');
  const dark = ref(false);
  const sidebarCollapsed = ref(false);

  function initFromConfig(config: PlatformRuntimeConfig): void {
    setLocale(config.locale);
    setDark(config.theme === 'dark');
    sidebarCollapsed.value = Boolean(config.sidebarCollapsed);
  }

  function setLocale(next: AppLocale): void {
    locale.value = next;
    setI18nLocale(next);
  }

  function setDark(enabled: boolean): void {
    dark.value = enabled;
    document.documentElement.classList.toggle('dark', enabled);
  }

  return {
    locale,
    dark,
    sidebarCollapsed,
    initFromConfig,
    setLocale,
    setDark,
  };
});
