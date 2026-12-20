/// <reference types="vite/client" />
/// <reference types="unplugin-icons/types/vue" />

type ViteCompression =
  'none' | 'gzip' | 'brotli' | 'both' | 'gzip-clear' | 'brotli-clear' | 'both-clear';

interface ImportMetaEnv {
  readonly VITE_APP_TITLE: string;
  readonly VITE_PORT: number;
  readonly VITE_PUBLIC_PATH: string;
  readonly VITE_API_BASE_URL: string;
  readonly VITE_ROUTER_HISTORY: string;
  readonly VITE_COMPRESSION: ViteCompression;
  readonly VITE_DROP_CONSOLE: boolean;
}

interface ImportMeta {
  readonly env: ImportMetaEnv;
}

interface AppBuildInfo {
  pkg: {
    name: string;
    version: string;
  };
  lastBuildTime: string;
}

declare const __APP_INFO__: AppBuildInfo;
