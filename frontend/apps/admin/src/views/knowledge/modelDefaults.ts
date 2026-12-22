import { defineStore } from 'pinia';
import { computed, type ComputedRef, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import { getModelDefaults, type KbModelDefaultsOut } from '@/api/knowledge';

export type DefaultModelKind = keyof KbModelDefaultsOut;

/**
 * 平台配没配知识库的默认 OCR、重排、图片理解模型。全应用查一次；查失败不记，下次要时重查。
 * 还没查到、查失败时 configured 为 true：选择框照旧写「默认」，不误报「未配置」。
 */
export const useModelDefaultsStore = defineStore('kb-model-defaults', () => {
  const defaults = ref<KbModelDefaultsOut | null>(null);
  let pending: Promise<void> | null = null;

  function load(): Promise<void> {
    pending ??= getModelDefaults().then(
      (value) => {
        defaults.value = value;
      },
      () => {
        pending = null;
      },
    );
    return pending;
  }

  function configured(kind: DefaultModelKind): boolean {
    return defaults.value?.[kind] ?? true;
  }

  return { defaults, load, configured };
});

/** 知识库上没选模型时选择框的占位：平台配了默认写「默认」，没配写「未配置」 */
export function useDefaultModelPlaceholder(kind: DefaultModelKind): ComputedRef<string> {
  const { t } = useI18n();
  const store = useModelDefaultsStore();
  void store.load();
  return computed(() => t(store.configured(kind) ? 'kbBases.modelDefault' : 'kbBases.modelUnset'));
}
