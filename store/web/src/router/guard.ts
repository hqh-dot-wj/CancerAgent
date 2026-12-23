import { ElMessageBox } from 'element-plus';
import { watch } from 'vue';
import type { RouteLocationNormalized, RouteLocationRaw, Router } from 'vue-router';
import { bindStatusHandlers, type StoreApiError } from '@/api/http';
import { showProblem } from '@/api/problem';
import type { SessionStore } from '@/stores/session';
import { canAccess } from './access';
import { safeRedirect } from './redirect';
import { firstPage, ROUTE_NAMES } from './routes';

/** 会话过期的错误码；密码不对、验证码不对也是 401，那些不能当成退出 */
const SESSION_LOST = 'UNAUTHENTICATED';
/** 一般的没有权限，403 页说的就是它 */
const PERMISSION_DENIED = 'PERMISSION_DENIED';

function loginLocation(from: Pick<RouteLocationNormalized, 'fullPath'>): RouteLocationRaw {
  const query = from.fullPath === '/' ? {} : { redirect: from.fullPath };
  return { name: ROUTE_NAMES.login, query };
}

async function ensureLoaded(session: SessionStore): Promise<void> {
  if (session.loaded) {
    return;
  }
  try {
    await session.refresh();
  } catch {
    // 连不上后端时按没登录处理，登录页提交时会显示具体的错误
  }
}

function decide(to: RouteLocationNormalized, session: SessionStore): true | RouteLocationRaw {
  const { me } = session;
  if (!me) {
    return loginLocation(to);
  }
  if (to.name === ROUTE_NAMES.home) {
    return firstPage(me) ?? true;
  }
  return canAccess(me, to.meta.access) || { name: ROUTE_NAMES.forbidden };
}

/** 登录过的再打开登录页：回到原来要去的地址 */
function afterLogin(to: RouteLocationNormalized, router: Router): RouteLocationRaw {
  const target = safeRedirect(to.query.redirect);
  return router.resolve(target).name === ROUTE_NAMES.login ? '/' : target;
}

/** 会话真的没了才去登录页，记住现在的地址 */
async function leaveIfLost(router: Router, session: SessionStore): Promise<void> {
  if (!(await session.expireIfLost())) {
    return;
  }
  const current = router.currentRoute.value;
  if (current.meta.public !== true) {
    void router.replace(loginLocation(current));
  }
}

/**
 * 身份可能变了，重新取 /me。当前页因此不能看了的，watchAccess 会换成 403 页，页面自己的提示
 * 跟着没了，原因（如发布者已停用）在这里说。
 */
async function recheckAccess(
  router: Router,
  session: SessionStore,
  error: StoreApiError,
): Promise<void> {
  const { access } = router.currentRoute.value.meta;
  await session.refresh();
  if (session.me && !canAccess(session.me, access) && error.code !== PERMISSION_DENIED) {
    showProblem(error);
  }
}

/**
 * 登录和身份的守卫，要在 app.use(router) 之前装好：
 * - 没登录的去登录页，记住原来的地址；身份不够的去 403 页；
 * - 用着的时候会话过期（接口 401），同样去登录页；
 * - 接口 403：身份可能变了（发布者被停用、角色变了），重新取 /me，当前页不能看了就去 403 页；
 * - 换了页面，原来那一页的确认框跟着关掉。
 */
export function installGuard(router: Router, useSession: () => SessionStore): void {
  router.beforeEach(async (to) => {
    const session = useSession();
    if (to.meta.public === true && to.name !== ROUTE_NAMES.login) {
      return true;
    }
    await ensureLoaded(session);
    if (to.name === ROUTE_NAMES.login) {
      return session.me ? afterLogin(to, router) : true;
    }
    return decide(to, session);
  });

  router.afterEach((to, from, failure) => {
    // 只是地址里的参数变了（换页签）不算换页面
    if (!failure && to.path !== from.path) {
      ElMessageBox.close();
    }
  });

  bindStatusHandlers({
    onUnauthorized: (error: StoreApiError) => {
      const session = useSession();
      const lost = error.code === undefined || error.code === SESSION_LOST;
      if (session.me && lost) {
        void leaveIfLost(router, session);
      }
    },
    onForbidden: (error: StoreApiError) => {
      const session = useSession();
      if (session.me) {
        recheckAccess(router, session, error).catch(() => undefined);
      }
    },
  });
}

/** 登录信息变了以后重新判断当前页；没登录的由退出和 401 的处理负责跳转 */
export function watchAccess(router: Router, session: SessionStore): void {
  watch(
    () => session.me,
    (me) => {
      const route = router.currentRoute.value;
      if (me && route.meta.public !== true && !canAccess(me, route.meta.access)) {
        void router.replace({ name: ROUTE_NAMES.forbidden });
      }
    },
  );
}
