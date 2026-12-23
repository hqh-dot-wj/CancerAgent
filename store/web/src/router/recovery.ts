import { ElMessage } from 'element-plus';
import { type Router, START_LOCATION } from 'vue-router';
import { i18n } from '@/plugins/i18n';

/**
 * 发了新版以后，开着的（或者缓存着的）旧页面要的分块已经没有了，那一页打不开。整页刷新一次就能
 * 拿到新版；刷过还不行的不再刷，免得一直转。
 */

/** 分块加载不到时的说法：Chrome 和 Firefox、Safari、Vite 预加载样式 */
const CHUNK_GONE =
  /dynamically imported module|importing a module script failed|unable to preload css/i;
/** 记在 sessionStorage 里，刷新以后还在；打开成功了就清掉 */
const RELOADED_KEY = 'store-web:reloaded';

/** 记下「刷过了」。已经刷过的、浏览器不让存的返回 false，不能再刷 */
function markReloaded(): boolean {
  try {
    if (sessionStorage.getItem(RELOADED_KEY) !== null) {
      return false;
    }
    sessionStorage.setItem(RELOADED_KEY, '1');
    return true;
  } catch {
    return false;
  }
}

function forgetReloaded(): void {
  try {
    sessionStorage.removeItem(RELOADED_KEY);
  } catch {
    // 不让存的，本来就没有
  }
}

/**
 * 是分块没了，就整页刷新并返回 true。href 是要打开的地址，不给就是现在这一页。
 * 断网时也是同样的说法，这时不刷：刷出来是浏览器自己的断网页，还不如留在原页。
 */
export function reloadOnce(error: unknown, href?: string): boolean {
  const gone = error instanceof Error && CHUNK_GONE.test(error.message);
  if (!gone || !navigator.onLine || !markReloaded()) {
    return false;
  }
  if (href !== undefined) {
    // 先换地址再刷新：地址带 # 的路由方式，直接跳过去不会重新加载
    window.history.pushState(null, '', href);
  }
  window.location.reload();
  return true;
}

/** 用着的时候打不开的页面。第一页就打不开的，应用还没启动，由 main.ts 处理 */
export function installRecovery(router: Router): void {
  router.onError((error: unknown, to, from) => {
    if (from === START_LOCATION || reloadOnce(error, router.resolve(to.fullPath).href)) {
      return;
    }
    console.error(error);
    ElMessage.error(i18n.global.t('errorPage.loadFailed'));
  });
  router.afterEach((_to, _from, failure) => {
    if (!failure) {
      forgetReloaded();
    }
  });
}
