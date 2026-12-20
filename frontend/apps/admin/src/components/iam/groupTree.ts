import type { GroupOut } from '@/api/groups';

/** ElTree / ElTreeSelect 的节点 */
export interface GroupTreeNode {
  value: string;
  label: string;
  disabled: boolean;
  children: GroupTreeNode[];
}

export type GroupLike = Pick<GroupOut, 'id' | 'name' | 'parent_id' | 'sort_order'>;

const PATH_SEPARATOR = ' / ';

function compareGroups(left: GroupLike, right: GroupLike): number {
  return left.sort_order - right.sort_order || left.name.localeCompare(right.name, 'zh-CN');
}

/** 每个部门的直接下级，按排序值、名称排；上级不存在的部门当作顶层（键为空串） */
function childrenByParent(groups: readonly GroupLike[]): Map<string, GroupLike[]> {
  const ids = new Set(groups.map((group) => group.id));
  const byParent = new Map<string, GroupLike[]>();
  for (const group of [...groups].sort(compareGroups)) {
    const parent = group.parent_id !== null && ids.has(group.parent_id) ? group.parent_id : '';
    byParent.set(parent, [...(byParent.get(parent) ?? []), group]);
  }
  return byParent;
}

/** 某个部门及其全部下级的 id（含自身）；移动部门时这些都不能选作新上级 */
export function subtreeIds(groups: readonly GroupLike[], rootId: string): Set<string> {
  const byParent = childrenByParent(groups);
  const found = new Set<string>();
  const pending = [rootId];
  while (pending.length > 0) {
    const current = pending.pop() ?? '';
    if (!found.has(current)) {
      found.add(current);
      pending.push(...(byParent.get(current) ?? []).map((child) => child.id));
    }
  }
  return found;
}

/**
 * 平铺的部门列表建成树。disabledIds 里的节点不可选（仍然显示，保持层级完整）。
 * 数据里即使有环也不会死循环：每个部门只挂一次。
 */
export function buildGroupTree(
  groups: readonly GroupLike[],
  disabledIds: ReadonlySet<string> = new Set(),
): GroupTreeNode[] {
  const byParent = childrenByParent(groups);
  const placed = new Set<string>();
  const build = (parentKey: string): GroupTreeNode[] =>
    (byParent.get(parentKey) ?? [])
      .filter((group) => !placed.has(group.id) && placed.add(group.id))
      .map((group) => ({
        value: group.id,
        label: group.name,
        disabled: disabledIds.has(group.id),
        children: build(group.id),
      }));
  return build('');
}

/** 部门的完整路径，如「研发中心 / 平台部」；不存在的 id 返回空串 */
export function groupPath(groups: readonly GroupLike[], groupId: string): string {
  const byId = new Map(groups.map((group) => [group.id, group]));
  const names: string[] = [];
  const seen = new Set<string>();
  let current = byId.get(groupId);
  while (current && !seen.has(current.id)) {
    seen.add(current.id);
    names.unshift(current.name);
    current = current.parent_id === null ? undefined : byId.get(current.parent_id);
  }
  return names.join(PATH_SEPARATOR);
}
