import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';

export type ViteCompression =
  'none' | 'gzip' | 'brotli' | 'both' | 'gzip-clear' | 'brotli-clear' | 'both-clear';

export interface ParsedViteEnv {
  VITE_APP_TITLE: string;
  VITE_PORT: number;
  VITE_PUBLIC_PATH: string;
  VITE_API_BASE_URL: string;
  VITE_ROUTER_HISTORY: string;
  VITE_COMPRESSION: ViteCompression;
  VITE_DROP_CONSOLE: boolean;
}

/** 将 loadEnv 读取的字符串环境变量转为强类型配置 */
export function wrapperEnv(envConf: Record<string, string>): ParsedViteEnv {
  const port = Number(envConf.VITE_PORT || 5173);
  return {
    VITE_APP_TITLE: envConf.VITE_APP_TITLE || '企业智能体平台',
    VITE_PORT: Number.isFinite(port) && port > 0 ? port : 5173,
    VITE_PUBLIC_PATH: envConf.VITE_PUBLIC_PATH || '/',
    VITE_API_BASE_URL: envConf.VITE_API_BASE_URL || '/api',
    VITE_ROUTER_HISTORY: envConf.VITE_ROUTER_HISTORY || 'h5',
    VITE_COMPRESSION: (envConf.VITE_COMPRESSION as ViteCompression) || 'none',
    VITE_DROP_CONSOLE: envConf.VITE_DROP_CONSOLE === 'true',
  };
}

/** 生成应用构建元信息（注入 window/__APP_INFO__，便于线上排障核对构建版本） */
export function createAppInfo(appDir: string): {
  pkg: { name: string; version: string };
  lastBuildTime: string;
} {
  const pkgPath = resolve(appDir, 'package.json');
  const pkg = JSON.parse(readFileSync(pkgPath, 'utf-8')) as {
    name: string;
    version: string;
  };
  const now = new Date();
  const pad = (n: number) => String(n).padStart(2, '0');
  const lastBuildTime =
    `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())} ` +
    `${pad(now.getHours())}:${pad(now.getMinutes())}:${pad(now.getSeconds())}`;

  return {
    pkg: { name: pkg.name, version: pkg.version },
    lastBuildTime,
  };
}
