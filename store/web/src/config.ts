import type { AppLocale } from '@/plugins/i18n';
import type { ThemeMode } from '@/plugins/theme';

/** public/platform-config.json：部署时可以直接改，不用重新构建 */
export interface RuntimeConfig {
  locale: AppLocale;
  theme: ThemeMode;
}

const DEFAULT_CONFIG: RuntimeConfig = { locale: 'zh-CN', theme: 'system' };

export async function loadRuntimeConfig(): Promise<RuntimeConfig> {
  try {
    const base = import.meta.env.BASE_URL || '/';
    const response = await fetch(`${base}platform-config.json`, { cache: 'no-cache' });
    const given = response.ok ? ((await response.json()) as Partial<RuntimeConfig>) : {};
    return { ...DEFAULT_CONFIG, ...given };
  } catch {
    // 文件没有或写坏了，用默认的照常启动
    return DEFAULT_CONFIG;
  }
}
