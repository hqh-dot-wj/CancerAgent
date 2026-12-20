import { useRouter } from 'vue-router';
import { ROUTE_NAMES } from '@/router/routes';
import { useSessionStore } from '@/stores/session';

/**
 * 退出登录并回到登录页（顶部用户菜单、强制改密页共用）。在 setup 里调用，拿到的函数可以直接绑到按钮上。
 * 接口失败（网络等）也会清掉本地登录状态，见 session.logout。
 */
export function useSignOut(): () => Promise<void> {
  const router = useRouter();
  const session = useSessionStore();
  return async () => {
    await session.logout();
    await router.replace({ name: ROUTE_NAMES.login });
  };
}
