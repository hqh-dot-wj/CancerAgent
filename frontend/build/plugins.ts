import { resolve } from 'node:path';
import VueI18nPlugin from '@intlify/unplugin-vue-i18n/vite';
import tailwindcss from '@tailwindcss/vite';
import vue from '@vitejs/plugin-vue';
import vueJsx from '@vitejs/plugin-vue-jsx';
import { visualizer } from 'rollup-plugin-visualizer';
import Icons from 'unplugin-icons/vite';
import type { PluginOption } from 'vite';
import svgLoader from 'vite-svg-loader';
import { createCompressPlugins } from './compress.ts';
import type { ViteCompression } from './utils.ts';

export interface CreatePluginsOptions {
  appDir: string;
  compression: ViteCompression;
  localesDir?: string;
  enableReport?: boolean;
}

/**
 * 组装平台统一的 Vite 8 插件链（对标 pure-admin-thin/i18n，并适配 Vite 8 + Tailwind v4）。
 */
export function createVitePlugins(options: CreatePluginsOptions): PluginOption[] {
  const { appDir, compression, localesDir = resolve(appDir, 'locales/**'), enableReport } = options;
  const lifecycle = process.env.npm_lifecycle_event ?? '';
  const shouldReport = enableReport ?? lifecycle === 'report';

  const plugins: PluginOption[] = [
    tailwindcss(),
    vue(),
    vueJsx(),
    VueI18nPlugin({
      include: [localesDir],
      runtimeOnly: true,
      compositionOnly: true,
      fullInstall: true,
    }),
    svgLoader(),
    Icons({
      compiler: 'vue3',
      scale: 1,
    }),
    ...createCompressPlugins(compression),
  ];

  if (shouldReport) {
    plugins.push(
      visualizer({
        filename: resolve(appDir, 'report.html'),
        open: false,
        gzipSize: true,
        brotliSize: true,
      }),
    );
  }

  return plugins;
}
