/// <reference types="vite/client" />
/// <reference types="@intlify/unplugin-vue-i18n/messages" />

interface ImportMetaEnv {
  readonly VITE_APP_TITLE: string;
  readonly VITE_PORT: number;
  readonly VITE_PUBLIC_PATH: string;
  readonly VITE_API_BASE_URL: string;
  readonly VITE_ROUTER_HISTORY: string;
  readonly VITE_COMPRESSION: string;
}

interface ImportMeta {
  readonly env: ImportMetaEnv;
}
