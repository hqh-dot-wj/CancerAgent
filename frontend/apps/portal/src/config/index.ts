const DEFAULT_CONFIG: PlatformRuntimeConfig = {
  title: import.meta.env.VITE_APP_TITLE || '企业智能体平台 · 前台门户',
  locale: 'zh-CN',
  theme: 'light',
};

let runtimeConfig: PlatformRuntimeConfig = { ...DEFAULT_CONFIG };

export async function loadRuntimeConfig(): Promise<PlatformRuntimeConfig> {
  try {
    const base = import.meta.env.BASE_URL || '/';
    const resp = await fetch(`${base}platform-config.json`, { cache: 'no-cache' });
    if (resp.ok) {
      const data = (await resp.json()) as Partial<PlatformRuntimeConfig>;
      runtimeConfig = { ...DEFAULT_CONFIG, ...data };
    }
  } catch {
    runtimeConfig = { ...DEFAULT_CONFIG };
  }
  return runtimeConfig;
}

export function getRuntimeConfig(): PlatformRuntimeConfig {
  return runtimeConfig;
}
