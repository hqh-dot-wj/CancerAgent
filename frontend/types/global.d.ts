/* eslint-disable @typescript-eslint/no-explicit-any */

type Recordable<T = any> = Record<string, T>;
type Nullable<T> = T | null;

interface PlatformRuntimeConfig {
  /** 平台名称（部署时可修改 public/platform-config.json 无需重新构建） */
  title: string;
  /** 默认语言 */
  locale: 'zh-CN' | 'en';
  /** 默认主题模式 */
  theme: 'light' | 'dark' | 'system';
  /** 侧边栏默认折叠状态（仅管理后台使用） */
  sidebarCollapsed?: boolean;
  /** 是否开启顶部标签页（仅管理后台使用） */
  showTabs?: boolean;
  /** API 前缀覆盖（可选，默认走构建时 VITE_API_BASE_URL） */
  apiBaseUrl?: string;
}
