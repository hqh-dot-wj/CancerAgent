import { effectScope, watch } from 'vue';
import type {
  NavigationGuardReturn,
  RouteLocationNormalized,
  RouteLocationRaw,
  Router,
} from 'vue-router';
import { safeRedirect } from './redirect';
import type { AuthSession } from './types';

export interface AuthGuardOptions {
  /** 取会话 store；守卫第一次运行时才调用，安装时 Pinia 可以还没激活 */
  session: () => AuthSession;
  /** 登录页路由名 */
  loginRoute: string;
  /** 改密页路由名（待改密时只能进这里） */
  passwordRoute: string;
  /** 无权限页路由名 */
  forbiddenRoute: string;
  /** 首页路径，默认 / */
  homePath?: string;
}

type RouteTarget = Pick<RouteLocationNormalized, 'name' | 'fullPath' | 'matched' | 'meta'>;

/** 路由链上每一层的 meta.perm 都要满足（父级分组也可以配权限） */
export function isRouteAllowed(
  route: Pick<RouteLocationNormalized, 'matched'>,
  has: (code: string) => boolean,
): boolean {
  return route.matched.every((record) => {
    const perm = record.meta.perm;
    return typeof perm !== 'string' || has(perm);
  });
}

function loginLocation(to: RouteTarget, options: AuthGuardOptions): RouteLocationRaw {
  const home = options.homePath ?? '/';
  if (to.fullPath === home) {
    return { name: options.loginRoute };
  }
  return { name: options.loginRoute, query: { redirect: to.fullPath } };
}

/** 已登录时该去哪：true 放行，否则是要跳去的位置 */
function accessDecision(
  to: RouteTarget,
  session: AuthSession,
  options: AuthGuardOptions,
): true | RouteLocationRaw {
  if (!session.isAuthenticated) {
    return loginLocation(to, options);
  }
  if (session.mustChangePassword) {
    return to.name === options.passwordRoute ? true : { name: options.passwordRoute };
  }
  return isRouteAllowed(to, (code) => session.has(code)) ? true : { name: options.forbiddenRoute };
}

async function ensureLoaded(session: AuthSession): Promise<void> {
  if (session.loaded) {
    return;
  }
  try {
    await session.fetchMe();
  } catch {
    // 网络等错误按未登录处理：登录页提交时会显示具体错误
  }
}

/** 已登录再访问登录页：回到 redirect（若安全且不是登录页本身），否则回首页 */
function landingAfterLogin(
  router: Router,
  to: RouteLocationNormalized,
  options: AuthGuardOptions,
): string {
  const home = options.homePath ?? '/';
  const target = safeRedirect(to.query.redirect, home);
  return router.resolve(target).name === options.loginRoute ? home : target;
}

async function guardNavigation(
  router: Router,
  to: RouteLocationNormalized,
  options: AuthGuardOptions,
): Promise<NavigationGuardReturn> {
  const session = options.session();
  if (to.name === options.loginRoute) {
    await ensureLoaded(session);
    return session.isAuthenticated ? landingAfterLogin(router, to, options) : true;
  }
  if (to.meta.public === true) {
    return true;
  }
  await ensureLoaded(session);
  return accessDecision(to, session, options);
}

/**
 * 会话刷新后（焦点刷新、收到 403）重新检查当前页：权限被收回跳 403，变成待改密跳改密页。
 * 未登录的情况由调用方处理（退出登录、401 回调），这里不重复跳转。
 */
function recheckCurrentRoute(router: Router, options: AuthGuardOptions): void {
  const session = options.session();
  const route = router.currentRoute.value;
  if (!session.isAuthenticated || route.matched.length === 0 || route.meta.public === true) {
    return;
  }
  const decision = accessDecision(route, session, options);
  if (decision !== true) {
    void router.replace(decision);
  }
}

/**
 * 安装登录与权限守卫：
 * - meta.public 直接放行；未加载会话时先拉 /me；
 * - 未登录跳登录页并带 redirect；待改密只能进改密页；meta.perm 不满足跳 403；
 * - 已登录访问登录页跳回 redirect 或首页。
 * 返回卸载函数（移除守卫并停止监听会话）。
 */
export function installAuthGuard(router: Router, options: AuthGuardOptions): () => void {
  // 独立作用域：监听只随卸载函数停止，不会挂到某个组件上
  const scope = effectScope(true);
  let watching = false;

  const removeGuard = router.beforeEach((to) => {
    if (!watching) {
      watching = true;
      scope.run(() =>
        watch(
          () => options.session().me,
          () => recheckCurrentRoute(router, options),
        ),
      );
    }
    return guardNavigation(router, to, options);
  });

  return () => {
    removeGuard();
    scope.stop();
  };
}
