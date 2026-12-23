import type { StoreVersionItem } from '@/api/store';

/** 默认升到最高的正式版；只有预发布时取最高的预发布。upgrades 是高的在前 */
export function preferredUpgrade(upgrades: readonly StoreVersionItem[]): string {
  const target = upgrades.find((item) => !item.prerelease) ?? upgrades[0];
  return target?.version ?? '';
}
