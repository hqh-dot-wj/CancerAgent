import type { App } from 'vue';
import type { Router } from 'vue-router';
import { createAuthPlugin } from './can';
import { installFocusRefresh, type FocusRefreshOptions } from './focus';
import { type AuthGuardOptions, installAuthGuard } from './guard';
import { type AuthStatusHandlers, createSessionStatusHandlers } from './status';
import type { ResettableSession } from './types';

export interface InstallAuthOptions extends Omit<AuthGuardOptions, 'session'> {
  /** 取会话 store；第一次用到时才调用，安装时 Pinia 可以还没激活 */
  session: () => ResettableSession;
  /** 把 401 / 403 回调接到应用的 api client，通常是 createAuthStatusRelay().bind */
  bindStatusHandlers(handlers: AuthStatusHandlers | undefined): void;
  /** 焦点刷新的选项（测试时可换 window） */
  focusRefresh?: FocusRefreshOptions;
}

/**
 * 一次装好登录与权限：<Can> / useCan、路由守卫、焦点刷新、接口 401 / 403 回调。
 * 须在 app.use(router) 之前调用，守卫要赶在首次导航前装好。
 * 返回卸载函数（移除守卫与焦点监听、解绑回调；app.use 装上的插件无法卸载）。
 */
export function installAuth(app: App, router: Router, options: InstallAuthOptions): () => void {
  const { session, bindStatusHandlers, focusRefresh, ...routes } = options;
  app.use(createAuthPlugin(session));
  const removeGuard = installAuthGuard(router, { ...routes, session });
  const removeFocus = installFocusRefresh(session, focusRefresh);
  bindStatusHandlers(
    createSessionStatusHandlers({ router, session, loginRoute: routes.loginRoute }),
  );
  return () => {
    removeGuard();
    removeFocus();
    bindStatusHandlers(undefined);
  };
}
