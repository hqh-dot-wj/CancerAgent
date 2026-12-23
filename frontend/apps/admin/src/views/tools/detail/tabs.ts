import { can } from '@agent-platform/shared';
import { computed, type Ref, watch, type WritableComputedRef } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import type { ToolOut } from '@/api/tools';
import { ROUTE_NAMES } from '@/router/routes';

/**
 * 工具详情页的页签（docs/design/toolhub-v1.md 12.4，executor-v1.md 11.3，store-v1.md 12.2）：
 * - MCP 工具：操作、设置、授权、引用；
 * - 函数工具：代码、版本、设置、授权、引用。代码要 tool.manage（代码里可能有业务逻辑），其余同 MCP 工具；
 * - 从仓库装的函数包：概览、配置、操作、版本、设置、授权、引用；技能在概览后面多一个说明（SKILL.md）。
 * 能进详情页的人（tool.read）都能看代码、授权以外的页签；授权页签要这个工具的 grant 动作或 tool.manage。
 */
export const TOOL_TABS = [
  'overview',
  'skill',
  'config',
  'operations',
  'code',
  'versions',
  'settings',
  'grants',
  'references',
] as const;

export type ToolTab = (typeof TOOL_TABS)[number];

const MCP_TABS: readonly ToolTab[] = ['operations', 'settings', 'grants', 'references'];
const FUNCTION_TABS: readonly ToolTab[] = ['code', 'versions', 'settings', 'grants', 'references'];
/** 从仓库装的工具自己的页签，内容在 package/PackageTab.vue；其余几个和别的工具共用 */
const PACKAGE_TABS: readonly ToolTab[] = ['overview', 'skill', 'config', 'operations', 'versions'];
const SHARED_TABS: readonly ToolTab[] = ['settings', 'grants', 'references'];

/** 页签名的文案键 */
export const TAB_I18N: Readonly<Record<ToolTab, string>> = {
  overview: 'tools.detail.tabs.overview',
  skill: 'tools.detail.tabs.skill',
  config: 'tools.detail.tabs.config',
  operations: 'tools.detail.tabs.operations',
  code: 'tools.detail.tabs.code',
  versions: 'tools.detail.tabs.versions',
  settings: 'tools.detail.tabs.settings',
  grants: 'tools.detail.tabs.grants',
  references: 'tools.detail.tabs.references',
};

type TabSubject = Pick<ToolOut, 'my_actions' | 'type' | 'source'>;

function tabsOf(tool: TabSubject): readonly ToolTab[] {
  if (tool.source === 'store') {
    return [...PACKAGE_TABS, ...SHARED_TABS].filter(
      (tab) => tab !== 'skill' || tool.type === 'skill',
    );
  }
  return tool.type === 'function' ? FUNCTION_TABS : MCP_TABS;
}

/** 这个工具的这个页签由 PackageTab 显示 */
export function isPackageTab(tool: TabSubject, tab: ToolTab): boolean {
  return tool.source === 'store' && PACKAGE_TABS.includes(tab);
}

export function visibleTabs(tool: TabSubject, manageable: boolean): ToolTab[] {
  const grantable = manageable || can(tool.my_actions, 'grant');
  return tabsOf(tool).filter(
    (tab) => (tab !== 'grants' || grantable) && (tab !== 'code' || manageable),
  );
}

/** 查询参数 ?tab= 转成能显示的页签；不认识或看不到时用第一个 */
export function resolveTab(value: unknown, visible: readonly ToolTab[]): ToolTab | undefined {
  return visible.find((tab) => tab === value) ?? visible[0];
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
