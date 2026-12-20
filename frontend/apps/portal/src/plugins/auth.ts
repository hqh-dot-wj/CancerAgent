import { installAuth } from '@agent-platform/auth';
import type { Pinia } from 'pinia';
import type { App } from 'vue';
import type { Router } from 'vue-router';
import { bindAuthStatusHandlers } from '@/api/client';
import { ROUTE_NAMES } from '@/router/routes';
import { useSessionStore } from '@/stores/session';

/**
 * 装配登录：<Can> / useCan、路由守卫、焦点刷新、接口 401 / 403 回调（逻辑在 @agent-platform/auth）。
 * 前台页面不配 meta.perm，守卫不会跳无权限页；forbiddenRoute 是守卫的必填项，指向首页兜底。
 * 须在 app.use(router) 之前调用，守卫要赶在首次导航前装好。
 */
export function setupAuth(app: App, pinia: Pinia, router: Router): () => void {
  return installAuth(app, router, {
    session: () => useSessionStore(pinia),
    loginRoute: ROUTE_NAMES.login,
    passwordRoute: ROUTE_NAMES.password,
    forbiddenRoute: ROUTE_NAMES.home,
    bindStatusHandlers: bindAuthStatusHandlers,
  });
}
