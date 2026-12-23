import { ElMessage } from 'element-plus';
import { useI18n } from 'vue-i18n';
import { useRouter } from 'vue-router';
import { ROUTE_NAMES } from '@/router/routes';
import { useDraftStore } from '@/stores/drafts';
import { useSessionStore } from '@/stores/session';

/**
 * 退出并回到登录页（用户菜单、账号设置共用）。没退成的留在原页并提示：会话还在，刷新又是登录着的，
 * 不能让人以为已经退出了。
 */
export function useSignOut(): () => Promise<void> {
  const { t } = useI18n();
  const router = useRouter();
  const session = useSessionStore();
  const drafts = useDraftStore();
  return async () => {
    try {
      await session.logout();
    } catch {
      ElMessage.error(t('auth.logoutFailed'));
      return;
    }
    drafts.clear();
    await router.replace({ name: ROUTE_NAMES.login });
  };
}

/**
 * 一次性链接（设密码、接受邀请）用完以后去登录页。浏览器里可能还登录着别的账号，先退出它，
 * 不然登录页会直接跳进它的首页。
 */
export function useLoginAfterLink(): () => Promise<void> {
  const router = useRouter();
  const session = useSessionStore();
  return async () => {
    // 这些页面不问 /me，不知道有没有人登录着；没有会话的退出也会成功
    if (session.me || !session.loaded) {
      // 退不掉也照常去登录：新账号登录会换掉 Cookie
      await session.logout().catch(session.reset);
    }
    await router.replace({ name: ROUTE_NAMES.login });
  };
}
