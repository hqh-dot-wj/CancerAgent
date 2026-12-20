/// <reference types="vite/client" />

import type { AppRouteMeta } from '@agent-platform/shared';

declare module 'vue-router' {
  // eslint-disable-next-line @typescript-eslint/no-empty-object-type
  interface RouteMeta extends AppRouteMeta {}
}
