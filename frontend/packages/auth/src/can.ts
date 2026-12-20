import { can as hasAction } from '@agent-platform/shared';
import { defineComponent, inject, type InjectionKey, type Plugin, type PropType } from 'vue';
import type { AuthSession } from './types';

/** 应用通过 createAuthPlugin 提供的会话取值函数 */
export const SESSION_INJECTION_KEY: InjectionKey<() => AuthSession> =
  Symbol('agent-platform:session');

/**
 * 让 <Can> 与 useCan() 拿到会话：main.ts 里 app.use(createAuthPlugin(() => useSessionStore(pinia)))。
 */
export function createAuthPlugin(useSession: () => AuthSession): Plugin {
  return {
    install(app) {
      app.provide(SESSION_INJECTION_KEY, useSession);
    },
  };
}

/** 权限条件：perm 是功能权限码；actions + action 是资源动作（后端返回的 my_actions） */
export interface CanRule {
  perm?: string;
  actions?: readonly string[] | null;
  action?: string;
}

export interface CanApi {
  /** 是否持有功能权限码（超级管理员恒为真） */
  has(perm: string): boolean;
  /** 资源动作是否在 actions 里 */
  can(actions: readonly string[] | null | undefined, action: string): boolean;
  /** 与 <Can> 同义：给了的条件都要满足；一个条件都没给时按无权限处理，避免漏配时误放行 */
  allows(rule: CanRule): boolean;
}

/** 组件内判断权限（需在 setup 中调用）；返回值读的是响应式会话，可放进 computed */
export function useCan(): CanApi {
  const useSession = inject(SESSION_INJECTION_KEY, null);
  if (!useSession) {
    throw new Error('useCan() 需要先安装 createAuthPlugin');
  }
  const session = useSession();

  const has = (perm: string): boolean => session.has(perm);
  const allows = (rule: CanRule): boolean => {
    if (rule.perm === undefined && rule.action === undefined) {
      return false;
    }
    const permOk = rule.perm === undefined || has(rule.perm);
    return permOk && (rule.action === undefined || hasAction(rule.actions, rule.action));
  };

  return { has, can: hasAction, allows };
}

/**
 * 按权限显示内容，无权限时不渲染默认插槽：
 * <Can perm="iam.user.create">…</Can>、<Can :actions="row.my_actions" action="edit">…</Can>。
 * 两种条件同时给时都要满足。
 */
export const Can = defineComponent({
  name: 'Can',
  props: {
    /** 需要的功能权限码 */
    perm: { type: String, default: undefined },
    /** 后端返回的 my_actions */
    actions: { type: Array as PropType<readonly string[] | null>, default: undefined },
    /** 需要的资源动作，配合 actions 使用 */
    action: { type: String, default: undefined },
  },
  setup(props, { slots }) {
    const { allows } = useCan();
    return () => (allows(props) ? slots.default?.() : null);
  },
});
