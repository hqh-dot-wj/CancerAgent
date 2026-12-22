import { can } from '@agent-platform/shared';
import {
  computed,
  type ComputedRef,
  inject,
  type InjectionKey,
  provide,
  type Ref,
  watch,
  type WritableComputedRef,
} from 'vue';
import { useRoute, useRouter } from 'vue-router';
import type { AgentOut } from '@/api/agents';
import { ROUTE_NAMES } from '@/router/routes';

/**
 * 智能体详情页的页签契约（docs/design/admin-agent-v1.md 第 1.2–1.4 节）。
 * - 每个页签组件的 props 是 AgentTabProps；改了智能体本身（设置、发布、回滚）时 emit('changed')，
 *   详情页据此重新拉智能体；
 * - 页签第一次打开时才挂载，切走不卸载：要知道自己是否正显示时用 useTabActive(名字)；
 * - 按钮、页签、调试面板出不出现一律用 agentAllows 判断，不直接读 my_actions。
 */
export const AGENT_TABS = ['build', 'versions', 'grants', 'settings'] as const;

export type AgentTab = (typeof AGENT_TABS)[number];

export const DEFAULT_TAB: AgentTab = 'build';

/** 资源动作：AgentOut.my_actions 的取值（后端 app/iam/permissions.py 的 ResourceType.AGENT） */
export type AgentAction =
  'view' | 'use' | 'edit' | 'publish' | 'grant' | 'transfer' | 'delete' | 'logs' | 'api_key';

/** 打开页签需要的动作 */
export const TAB_ACTION: Readonly<Record<AgentTab, AgentAction>> = {
  build: 'view',
  versions: 'view',
  grants: 'grant',
  settings: 'edit',
};

/** 页签名的文案键（agents.tabs.<页签>，在 locales/agents/） */
export const TAB_I18N: Readonly<Record<AgentTab, string>> = {
  build: 'agents.tabs.build',
  versions: 'agents.tabs.versions',
  grants: 'agents.tabs.grants',
  settings: 'agents.tabs.settings',
};

export interface AgentTabProps {
  agent: AgentOut;
}

/**
 * 当前登录人能不能在这个智能体上做 action：按 my_actions 判断；没加载到时一律为否。
 * @example const editable = computed(() => agentAllows(props.agent, 'edit'));
 */
export function agentAllows(
  agent: Pick<AgentOut, 'my_actions'> | null | undefined,
  action: AgentAction,
): boolean {
  return can(agent?.my_actions, action);
}

/** 能看到的页签，按固定顺序；只有 agent.manage_any 的人只剩授权页签 */
export function visibleTabs(agent: Pick<AgentOut, 'my_actions'>): AgentTab[] {
  return AGENT_TABS.filter((tab) => agentAllows(agent, TAB_ACTION[tab]));
}

/** 查询参数 ?tab= 转成能显示的页签；不认识或看不到时用默认页签，默认的也看不到时用第一个 */
export function resolveTab(value: unknown, visible: readonly AgentTab[]): AgentTab | undefined {
  const match = visible.find((tab) => tab === value);
  return match ?? (visible.includes(DEFAULT_TAB) ? DEFAULT_TAB : visible[0]);
}

const ACTIVE_TAB_KEY: InjectionKey<Readonly<Ref<AgentTab | undefined>>> =
  Symbol('admin:agent-active-tab');

/** 详情页调用：把当前页签提供给各页签组件 */
export function provideActiveTab(active: Readonly<Ref<AgentTab | undefined>>): void {
  provide(ACTIVE_TAB_KEY, active);
}

/** 页签组件调用：自己是否正显示；没有提供者时（单独挂载、测试）恒为真 */
export function useTabActive(name: AgentTab): ComputedRef<boolean> {
  const active = inject(ACTIVE_TAB_KEY, null);
  return computed(() => (active ? active.value === name : true));
}

/**
 * 详情页的当前页签与查询参数 ?tab= 双向同步：读取时按能看到的页签解析，切页签时 router.replace 写回
 * （不进历史记录）；?tab= 写的是看不到或不认识的页签时改成实际显示的那个。
 * 只在智能体详情路由上改地址：离开详情页的那一刻 route 已经是别的页面了。
 */
export function useTabQuery(
  tabs: Readonly<Ref<readonly AgentTab[]>>,
): WritableComputedRef<AgentTab | undefined> {
  const route = useRoute();
  const router = useRouter();

  function replaceTab(tab: AgentTab | undefined): void {
    if (tab === undefined || route.name !== ROUTE_NAMES.agentDetail) {
      return;
    }
    if (route.query.tab !== tab) {
      void router.replace({ query: { ...route.query, tab } });
    }
  }

  const active = computed<AgentTab | undefined>({
    get: () => resolveTab(route.query.tab, tabs.value),
    set: replaceTab,
  });

  watch(
    () => [active.value, route.query.tab] as const,
    ([tab, query]) => {
      if (query !== undefined) {
        replaceTab(tab);
      }
    },
    { immediate: true },
  );

  return active;
}
