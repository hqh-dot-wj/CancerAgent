const DEFAULT_CONFIG: PlatformRuntimeConfig = {
  title: import.meta.env.VITE_APP_TITLE || '企业智能体平台 · 管理后台',
  locale: 'zh-CN',
  theme: 'light',
  sidebarCollapsed: false,
  showTabs: true,
};

let runtimeConfig: PlatformRuntimeConfig = { ...DEFAULT_CONFIG };

/**
 * 启动前加载 public/platform-config.json，支持不重新构建即可按环境修改部署参数。
 */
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
