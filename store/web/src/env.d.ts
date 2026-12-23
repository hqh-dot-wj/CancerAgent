/// <reference types="vite/client" />

import type { Access } from '@/router/access';

declare module 'vue-router' {
  interface RouteMeta {
    /** 页面名在 i18n 里的键：菜单和浏览器标题用 */
    titleKey?: string;
    /** 不登录也能进：登录、一次性链接、403、404 */
    public?: boolean;
    /** 要什么身份，满足其中一种就行；不写的登录即可 */
    access?: readonly Access[];
    /** 不进菜单的页面高亮哪个菜单项：那个菜单页的路由名 */
    menu?: string;
  }
}
