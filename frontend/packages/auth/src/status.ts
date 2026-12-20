import type { ProblemDetail } from '@agent-platform/api-client';
import type { Router } from 'vue-router';
import type { ResettableSession } from './types';

/** 待改密时其他接口返回 403 的错误码（后端 current_principal） */
export const PASSWORD_CHANGE_REQUIRED = 'PASSWORD_CHANGE_REQUIRED';

/** api client 的 401 / 403 回调（createApiClient 的 onUnauthorized、onForbidden） */
export interface AuthStatusHandlers {
  onUnauthorized(problem: ProblemDetail): void;
  onForbidden(problem: ProblemDetail): void;
}

/**
 * 回调中转：api client 在模块加载时就要创建，那时还没有 router 和 store，
 * 所以 client 的回调先指向中转，装配登录时再 bind 真正的处理函数。
 */
export interface AuthStatusRelay extends AuthStatusHandlers {
  /** 绑定处理函数；传 undefined 解绑（测试用） */
  bind(next: AuthStatusHandlers | undefined): void;
}

export function createAuthStatusRelay(): AuthStatusRelay {
  let handlers: AuthStatusHandlers | undefined;
  return {
    onUnauthorized: (problem) => handlers?.onUnauthorized(problem),
    onForbidden: (problem) => handlers?.onForbidden(problem),
    bind: (next) => {
      handlers = next;
    },
  };
}

export interface SessionStatusOptions {
  router: Router;
  session: () => ResettableSession;
  /** 登录页路由名 */
  loginRoute: string;
}

/**
 * 会话过期（已登录时收到 401）：清掉本地状态，带上当前页去登录。
 * 登录失败、启动时未登录这类 401 由登录页和守卫处理，这里不管。
 */
function handleUnauthorized(options: SessionStatusOptions): void {
  const session = options.session();
  if (!session.isAuthenticated) {
    return;
  }
  session.reset();
  const current = options.router.currentRoute.value;
  if (current.meta.public === true) {
    return;
  }
  void options.router.replace({ name: options.loginRoute, query: { redirect: current.fullPath } });
}

/** 收到 403：权限或改密状态可能变了，重新拉 /me；守卫会据此把人带到 403 页或改密页 */
function handleForbidden(session: ResettableSession, problem: ProblemDetail): void {
  if (!session.isAuthenticated) {
    return;
  }
  // 待改密立即刷新；其余 403 走默认节流，短时间内多个 403 只拉一次
  void session.refresh(problem.code === PASSWORD_CHANGE_REQUIRED ? 0 : undefined);
}

/** 与应用无关的 401 / 403 处理；应用只提供 router、会话和登录页路由名 */
export function createSessionStatusHandlers(options: SessionStatusOptions): AuthStatusHandlers {
  return {
    onUnauthorized: () => handleUnauthorized(options),
    onForbidden: (problem) => handleForbidden(options.session(), problem),
  };
}
