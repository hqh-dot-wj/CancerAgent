import { defineStore } from 'pinia';
import { ref } from 'vue';
import { type PortalLocale, setPortalLocale } from '@/plugins/i18n';

export const usePortalStore = defineStore('portal-app', () => {
  const locale = ref<PortalLocale>('zh-CN');
  const dark = ref(false);

  function initFromConfig(config: PlatformRuntimeConfig): void {
    setLocale(config.locale);
    setDark(config.theme === 'dark');
  }

  function setLocale(next: PortalLocale): void {
    locale.value = next;
    setPortalLocale(next);
  }

  function setDark(enabled: boolean): void {
    dark.value = enabled;
    document.documentElement.classList.toggle('dark', enabled);
  }

  return {
    locale,
    dark,
    initFromConfig,
    setLocale,
    setDark,
  };
});
