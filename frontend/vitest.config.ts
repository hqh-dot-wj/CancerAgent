import { resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import VueI18nPlugin from '@intlify/unplugin-vue-i18n/vite';
import vue from '@vitejs/plugin-vue';
import { defineConfig, type TestProjectInlineConfiguration } from 'vitest/config';

const frontendDir = fileURLToPath(new URL('.', import.meta.url));

/**
 * 应用测试与 vite.config 的解析方式一致：根目录是应用目录（.env、vue 依赖从这里找），
 * @/ 指向 src，.vue 可以导入，locales/**（含按领域分的子目录）合并进 i18n 消息。
 */
function appProject(name: 'admin' | 'portal'): TestProjectInlineConfiguration {
  const appDir = resolve(frontendDir, 'apps', name);
  return {
    root: appDir,
    plugins: [
      vue(),
      VueI18nPlugin({
        include: [resolve(appDir, 'locales/**')],
        compositionOnly: true,
        fullInstall: true,
      }),
    ],
    resolve: {
      alias: { '@': resolve(appDir, 'src') },
    },
    test: {
      name,
      environment: 'jsdom',
      include: ['src/**/*.test.ts'],
    },
  };
}

export default defineConfig({
  test: {
    projects: [
      {
        test: {
          name: 'packages',
          environment: 'jsdom',
          include: ['packages/*/src/**/*.test.ts'],
        },
      },
      appProject('admin'),
      appProject('portal'),
    ],
  },
});
