import type { PluginOption } from 'vite';
import { compression } from 'vite-plugin-compression2';
import type { ViteCompression } from './utils.ts';

/**
 * 生产产物静态压缩配置（对齐 pure-admin-thin，基于现代 vite-plugin-compression2）。
 * 支持：none | gzip | brotli | both | gzip-clear | brotli-clear | both-clear
 */
export function createCompressPlugins(mode: ViteCompression): PluginOption[] {
  if (!mode || mode === 'none') {
    return [];
  }

  const deleteOriginalAssets = mode.includes('clear');
  const threshold = 1024;
  const plugins: PluginOption[] = [];

  if (mode.includes('gzip') || mode.includes('both')) {
    plugins.push(
      compression({
        algorithms: ['gzip'],
        threshold,
        deleteOriginalAssets,
      }),
    );
  }

  if (mode.includes('brotli') || mode.includes('both')) {
    plugins.push(
      compression({
        algorithms: ['brotliCompress'],
        threshold,
        deleteOriginalAssets,
      }),
    );
  }

  return plugins;
}
