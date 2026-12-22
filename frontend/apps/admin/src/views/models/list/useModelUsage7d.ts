import { useCan } from '@agent-platform/auth';
import { EMPTY_VALUE } from '@agent-platform/shared';
import { shallowRef } from 'vue';
import { getUsageGroups, type UsageGroupsOut } from '@/api/modelHubUsage';
import { useLatestLoad } from '@/composables/useLatestLoad';

/**
 * 模型列表的「近 7 天调用」「近 7 天费用」：一次请求按模型分组（要 model.read），前端按 model_id 合并。
 * 分组只返回前 GROUP_LIMIT 个，其余合并进 others：others 为空时没出现的模型就是 0，
 * 不为空时说不准，显示「—」。加载失败也显示「—」，不弹提示。
 */

export interface ModelUsage7d {
  calls: number;
  costCny: number;
}

export const WINDOW_DAYS = 7;
const DAY_MS = 86_400_000;
/** 后端 GROUPS_MAX_LIMIT */
const GROUP_LIMIT = 200;
/** 费用最多显示 4 位小数，去掉末尾的 0 */
const COST_DIGITS = 4;
const ZERO: ModelUsage7d = { calls: 0, costCny: 0 };

export interface UsageByModel {
  rows: Map<string, ModelUsage7d>;
  /** 没有被合并进 others 的分组：没出现的模型就是 0 */
  complete: boolean;
}

export function usageSince(now: number = Date.now()): string {
  return new Date(now - WINDOW_DAYS * DAY_MS).toISOString();
}

export function usageByModel(groups: UsageGroupsOut): UsageByModel {
  const rows = new Map<string, ModelUsage7d>();
  for (const item of groups.items) {
    if (item.key) {
      rows.set(item.key, { calls: item.calls, costCny: item.cost_cny });
    }
  }
  return { rows, complete: !groups.others };
}

export function usageOf(
  usage: UsageByModel | undefined,
  modelId: string,
): ModelUsage7d | undefined {
  if (!usage) {
    return undefined;
  }
  return usage.rows.get(modelId) ?? (usage.complete ? ZERO : undefined);
}

export function costText(usage: ModelUsage7d | undefined): string {
  return usage ? String(Number(usage.costCny.toFixed(COST_DIGITS))) : EMPTY_VALUE;
}

export function callsText(usage: ModelUsage7d | undefined): string {
  return usage ? String(usage.calls) : EMPTY_VALUE;
}

export function useModelUsage7d() {
  const { has } = useCan();
  const load = useLatestLoad();
  const usage = shallowRef<UsageByModel>();

  function reload(): Promise<void> {
    if (!has('model.read')) {
      return Promise.resolve();
    }
    const query = { group_by: 'model' as const, since: usageSince(), limit: GROUP_LIMIT };
    return load.run(
      (signal) => getUsageGroups(query, signal),
      (groups) => {
        usage.value = usageByModel(groups);
      },
    );
  }

  void reload();
  return {
    reload,
    usageOf: (modelId: string): ModelUsage7d | undefined => usageOf(usage.value, modelId),
  };
}
