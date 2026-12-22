import { inject, onScopeDispose } from 'vue';
import { useI18n } from 'vue-i18n';
import { matchedRouteKey, onBeforeRouteLeave, onBeforeRouteUpdate } from 'vue-router';
import { confirmed } from '@/components/common/confirm';

/**
 * 离开编辑器前先保存（admin-agent-v1.md 第 3.2 节）：
 * - 页面隐藏（切标签页、最小化）时 flush；
 * - 离开路由、或换到另一个智能体（/agents/a → /agents/b 是同一条路由，只触发 update）之前 flush，
 *   还没存上时弹确认框；
 * - 关闭、刷新页面时还有没存上的修改，弹浏览器原生的提示（beforeunload 里等不了请求）。
 * 编辑器卸载时的保存在 useDraftEditor 里。
 */
export interface LeaveGuardOptions {
  /** 还有要保存的修改；智能体已被删除时为 false，存不上了，离开时不拦 */
  unsaved(): boolean;
  /** 立即保存并等它结束 */
  flush(): Promise<boolean>;
}

export function useLeaveGuard(options: LeaveGuardOptions): void {
  const { t } = useI18n();

  async function guard(): Promise<boolean> {
    if (options.unsaved()) {
      await options.flush();
    }
    // 保存时才发现智能体已被删除（刚删完正跳回列表）的，unsaved 变成 false，直接放行
    if (!options.unsaved()) {
      return true;
    }
    return confirmed({
      title: t('agentEditor.leave.title'),
      message: t('agentEditor.leave.message'),
      confirmText: t('agentEditor.leave.confirm'),
      danger: true,
    });
  }

  // 不在 <router-view> 之下（单独挂载的组件测试）时没有可挂的路由守卫
  if (inject(matchedRouteKey, null)?.value) {
    onBeforeRouteLeave(guard);
    // 只换查询参数（?tab=）还在同一个编辑器里；路径变了是换了智能体
    onBeforeRouteUpdate((to, from) => (to.path === from.path ? true : guard()));
  }

  function onUnload(event: BeforeUnloadEvent): void {
    if (options.unsaved()) {
      event.preventDefault();
      // 旧版浏览器要求设置 returnValue 才弹提示
      event.returnValue = '';
    }
  }

  function onVisibility(): void {
    if (document.visibilityState === 'hidden') {
      void options.flush();
    }
  }

  window.addEventListener('beforeunload', onUnload);
  document.addEventListener('visibilitychange', onVisibility);
  onScopeDispose(() => {
    window.removeEventListener('beforeunload', onUnload);
    document.removeEventListener('visibilitychange', onVisibility);
  });
}
