import { resolve } from 'node:path';
import type { UserConfig } from 'vite';
import { loadEnv } from 'vite';
import { optimizeExclude, optimizeInclude } from './optimize.ts';
import { createVitePlugins } from './plugins.ts';
import { createAppInfo, wrapperEnv } from './utils.ts';

export interface AppViteConfigOptions {
  appDir: string;
  mode: string;
  apiProxyTarget?: string;
  apiProxyPrefix?: string;
  extraOptimizeInclude?: string[];
}

/**
 * 为 Monorepo 下各前端应用生成统一的 Vite 8 + Rolldown 工程配置。
 */
export function createAppViteConfig(options: AppViteConfigOptions): UserConfig {
  const {
    appDir,
    mode,
    apiProxyTarget = 'http://localhost:8000',
    apiProxyPrefix = '/api',
    extraOptimizeInclude = [],
  } = options;

  const rawEnv = loadEnv(mode, appDir);
  const env = wrapperEnv(rawEnv);
  const appInfo = createAppInfo(appDir);

  return {
    base: env.VITE_PUBLIC_PATH,
    root: appDir,
    resolve: {
      alias: {
        '@': resolve(appDir, 'src'),
        '@build': resolve(appDir, '../../build'),
      },
    },
    server: {
      port: env.VITE_PORT,
      host: '0.0.0.0',
      proxy: {
        [apiProxyPrefix]: {
          target: apiProxyTarget,
          changeOrigin: true,
        },
      },
      warmup: {
        clientFiles: ['./index.html', './src/{views,components}/*'],
      },
    },
    plugins: createVitePlugins({
      appDir,
      compression: env.VITE_COMPRESSION,
    }),
    optimizeDeps: {
      include: [...optimizeInclude, ...extraOptimizeInclude],
      exclude: optimizeExclude,
    },
    css: {
      preprocessorOptions: {
        scss: {
          charset: false,
        },
      },
    },
    build: {
      target: 'es2022',
      sourcemap: mode === 'staging',
      chunkSizeWarningLimit: 1500,
      rolldownOptions: {
        output: {
          chunkFileNames: 'static/js/[name]-[hash].js',
          entryFileNames: 'static/js/[name]-[hash].js',
          assetFileNames: 'static/[ext]/[name]-[hash].[ext]',
          codeSplitting: {
            groups: [
              {
                name: 'vue-vendor',
                test: /node_modules[\\/](vue|vue-router|pinia|@vue)[\\/]/,
                priority: 30,
              },
              {
                name: 'element-plus',
                test: /node_modules[\\/](element-plus|@element-plus)[\\/]/,
                priority: 25,
              },
              {
                name: 'i18n-vendor',
                test: /node_modules[\\/](vue-i18n|@intlify)[\\/]/,
                priority: 20,
              },
            ],
          },
        },
      },
    },
    define: {
      __INTLIFY_PROD_DEVTOOLS__: false,
      __APP_INFO__: JSON.stringify(appInfo),
    },
  };
}
