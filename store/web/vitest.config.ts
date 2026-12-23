import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import VueI18nPlugin from '@intlify/unplugin-vue-i18n/vite';
import vue from '@vitejs/plugin-vue';
import { defineConfig } from 'vitest/config';

const appDir = dirname(fileURLToPath(import.meta.url));

/** 解析方式和 vite.config.ts 一致：@/ 指向 src，locales/** 合并进 i18n 消息 */
export default defineConfig({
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
    environment: 'jsdom',
    include: ['src/**/*.test.ts'],
    // 页面测试第一次打开一个页面要现编译，机器忙的时候超过默认的 5 秒
    testTimeout: 20_000,
  },
});
