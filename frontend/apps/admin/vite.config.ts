import { dirname } from 'node:path';
import { fileURLToPath } from 'node:url';
import { defineConfig } from 'vite';
import { createAppViteConfig } from '../../build/config.ts';

const appDir = dirname(fileURLToPath(import.meta.url));

export default defineConfig(({ mode }) =>
  createAppViteConfig({
    appDir,
    mode,
    apiProxyTarget: 'http://localhost:8000',
    apiProxyPrefix: '/api',
    extraOptimizeInclude: ['element-plus'],
  }),
);
