import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import VueI18nPlugin from '@intlify/unplugin-vue-i18n/vite';
import tailwindcss from '@tailwindcss/vite';
import vue from '@vitejs/plugin-vue';
import { defineConfig, loadEnv } from 'vite';
import { compression } from 'vite-plugin-compression2';

const appDir = dirname(fileURLToPath(import.meta.url));

export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, appDir);
  const port = Number(env.VITE_PORT || 5175);
  const comp = env.VITE_COMPRESSION || 'none';

  return {
    base: env.VITE_PUBLIC_PATH || '/',
    resolve: {
      alias: {
        '@': resolve(appDir, 'src'),
      },
    },
    plugins: [
      tailwindcss(),
      vue(),
      VueI18nPlugin({
        include: [resolve(appDir, 'locales/**')],
        runtimeOnly: true,
        compositionOnly: true,
        fullInstall: true,
      }),
      ...(comp === 'gzip' || comp === 'both' ? [compression({ algorithms: ['gzip'] })] : []),
      ...(comp === 'brotli' || comp === 'both'
        ? [compression({ algorithms: ['brotliCompress'] })]
        : []),
    ],
    server: {
      port,
      host: '0.0.0.0',
      proxy: {
        '/store/api': {
          target: 'http://localhost:8002',
          changeOrigin: true,
        },
      },
    },
    build: {
      target: 'es2022',
      sourcemap: mode === 'staging',
      rolldownOptions: {
        output: {
          chunkFileNames: 'static/js/[name]-[hash].js',
          entryFileNames: 'static/js/[name]-[hash].js',
          assetFileNames: 'static/[ext]/[name]-[hash].[ext]',
        },
      },
    },
    define: {
      __INTLIFY_PROD_DEVTOOLS__: false,
    },
  };
});
