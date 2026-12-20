import type { GroupCreateIn, GroupOut, GroupUpdateIn } from '@/api/groups';
import { buildGroupTree, type GroupLike } from '@/components/iam/groupTree';

/** 部门表单：上级用 GroupTreeSelect 的 id 数组表示，空数组即顶层 */
export interface GroupForm {
  name: string;
  parent: string[];
  sortOrder: number;
}

/** 部门节点菜单的命令 */
export const GROUP_COMMANDS = ['createChild', 'edit', 'delete'] as const;
export type GroupCommand = (typeof GROUP_COMMANDS)[number];

/** ElDropdown 的 command 参数是 string | number | object，这里收窄成菜单命令 */
export function isGroupCommand(value: unknown): value is GroupCommand {
  return GROUP_COMMANDS.some((command) => command === value);
}

/** 列表变化后要选中的部门：原来选中的还在就保留，否则选第一个顶层部门；没有部门时为空串 */
export function pickSelectedGroup(groups: readonly GroupLike[], currentId: string): string {
  if (groups.some((group) => group.id === currentId)) {
    return currentId;
  }
  return buildGroupTree(groups)[0]?.value ?? '';
}

/** 与后端 GROUP_NOT_EMPTY 同一口径：没有下级部门、没有直属成员才能删除 */
export function isGroupDeletable(groups: readonly GroupOut[], groupId: string): boolean {
  const group = groups.find((item) => item.id === groupId);
  if (!group || group.member_count > 0) {
    return false;
  }
  return !groups.some((item) => item.parent_id === groupId);
}

/** 全部上级部门的 id，从直接上级往上；数据里有环也会停下 */
export function ancestorIds(groups: readonly GroupLike[], groupId: string): string[] {
  const byId = new Map(groups.map((group) => [group.id, group]));
  const found: string[] = [];
  let parentId = byId.get(groupId)?.parent_id ?? null;
  while (parentId !== null && byId.has(parentId) && !found.includes(parentId)) {
    found.push(parentId);
    parentId = byId.get(parentId)?.parent_id ?? null;
  }
  return found;
}

/** 部门树的名称筛选：关键词为空时全部显示，否则名称包含关键词（不区分大小写） */
export function matchesGroupName(keyword: string, name: string): boolean {
  const query = keyword.trim().toLocaleLowerCase();
  return query === '' || name.toLocaleLowerCase().includes(query);
}

/** 表单初始值：编辑时取部门现状；新建时上级为 parentId（不传为顶层） */
export function groupFormOf(group?: GroupOut, parentId = ''): GroupForm {
  if (group) {
    return {
      name: group.name,
      parent: group.parent_id === null ? [] : [group.parent_id],
      sortOrder: group.sort_order,
    };
  }
  return { name: '', parent: parentId ? [parentId] : [], sortOrder: 0 };
}

export function groupCreateInput(form: GroupForm): GroupCreateIn {
  return {
    name: form.name.trim(),
    parent_id: form.parent[0] ?? null,
    sort_order: form.sortOrder,
  };
}

/**
 * 编辑的请求体：只带改了的字段。上级被清空时显式传 parent_id: null（移到顶层），
 * 上级没变时不传 parent_id（后端按「不移动」处理）。
 */
export function groupUpdatePatch(group: GroupOut, form: GroupForm): GroupUpdateIn {
  const patch: GroupUpdateIn = {};
  const name = form.name.trim();
  const parentId = form.parent[0] ?? null;
  if (name !== group.name) {
    patch.name = name;
  }
  if (form.sortOrder !== group.sort_order) {
    patch.sort_order = form.sortOrder;
  }
  if (parentId !== group.parent_id) {
    patch.parent_id = parentId;
  }
  return patch;
}
