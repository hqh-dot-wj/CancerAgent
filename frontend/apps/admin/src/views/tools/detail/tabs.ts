import { can } from '@agent-platform/shared';
import { computed, type Ref, watch, type WritableComputedRef } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import type { ToolOut } from '@/api/tools';
import { ROUTE_NAMES } from '@/router/routes';

/**
 * 工具详情页的页签（docs/design/toolhub-v1.md 12.4）：操作、设置、授权、引用。
 * 能进详情页的人（tool.read）都能看操作、设置、引用；授权页签要这个工具的 grant 动作或 tool.manage。
 */
export const TOOL_TABS = ['operations', 'settings', 'grants', 'references'] as const;

export type ToolTab = (typeof TOOL_TABS)[number];

export const DEFAULT_TAB: ToolTab = 'operations';

/** 页签名的文案键 */
export const TAB_I18N: Readonly<Record<ToolTab, string>> = {
  operations: 'tools.detail.tabs.operations',
  settings: 'tools.detail.tabs.settings',
  grants: 'tools.detail.tabs.grants',
  references: 'tools.detail.tabs.references',
};

export function visibleTabs(tool: Pick<ToolOut, 'my_actions'>, manageable: boolean): ToolTab[] {
  const grantable = manageable || can(tool.my_actions, 'grant');
  return TOOL_TABS.filter((tab) => tab !== 'grants' || grantable);
}

/** 查询参数 ?tab= 转成能显示的页签；不认识或看不到时用默认页签 */
export function resolveTab(value: unknown, visible: readonly ToolTab[]): ToolTab | undefined {
  const match = visible.find((tab) => tab === value);
  return match ?? (visible.includes(DEFAULT_TAB) ? DEFAULT_TAB : visible[0]);
}

/**
 * 当前页签与 ?tab= 双向同步（同 views/agents/tabs.ts 的 useTabQuery）：切页签时 router.replace 写回，
 * ?tab= 写的是看不到或不认识的页签时改成实际显示的那个。只在工具详情路由上改地址。
 */
export function useToolTab(
  tabs: Readonly<Ref<readonly ToolTab[]>>,
): WritableComputedRef<ToolTab | undefined> {
  const route = useRoute();
  const router = useRouter();

  function replaceTab(tab: ToolTab | undefined): void {
    if (tab === undefined || route.name !== ROUTE_NAMES.toolDetail) {
      return;
    }
    if (route.query.tab !== tab) {
      void router.replace({ query: { ...route.query, tab } });
    }
  }

  const active = computed<ToolTab | undefined>({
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
