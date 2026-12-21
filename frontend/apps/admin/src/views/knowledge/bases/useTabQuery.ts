import { computed, type Ref, watch, type WritableComputedRef } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { ROUTE_NAMES } from '@/router/routes';
import { type KnowledgeTab, resolveTab } from '../tabs';

/**
 * 详情页的当前页签与查询参数 ?tab= 双向同步：读取时按能看到的页签解析，
 * 切页签时 router.replace 写回（不进历史记录）；?tab= 写的是看不到或不认识的页签时改成实际显示的那个。
 * 只在知识库详情路由上改地址：离开详情页的那一刻 route 已经是别的页面了。
 */
export function useTabQuery(
  tabs: Readonly<Ref<readonly KnowledgeTab[]>>,
): WritableComputedRef<KnowledgeTab | undefined> {
  const route = useRoute();
  const router = useRouter();

  function replaceTab(tab: KnowledgeTab | undefined): void {
    if (tab === undefined || route.name !== ROUTE_NAMES.knowledgeDetail) {
      return;
    }
    if (route.query.tab !== tab) {
      void router.replace({ query: { ...route.query, tab } });
    }
  }

  const active = computed<KnowledgeTab | undefined>({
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
