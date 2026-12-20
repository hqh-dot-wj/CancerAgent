import { afterEach, describe, expect, it, vi } from 'vitest';
import type { GroupOut } from '@/api/groups';
import GroupTree from './GroupTree.vue';
import { flush, menuItemOf, mount, typeInto, unmountAll } from '@/testing';

function group(id: string, name: string, parentId: string | null, memberCount = 0): GroupOut {
  return { id, name, parent_id: parentId, sort_order: 0, member_count: memberCount };
}

// 研发中心 ─┬─ 平台部 ── 基础组
//           └─ 产品部（有成员）
const groups = [
  group('rd', '研发中心', null),
  group('platform', '平台部', 'rd'),
  group('product', '产品部', 'rd', 3),
  group('infra', '基础组', 'platform'),
];

const MANAGER = { permissions: ['iam.group.read', 'iam.group.manage'] };

function visibleLabels(root: HTMLElement): string[] {
  return [...root.querySelectorAll<HTMLElement>('.el-tree-node')]
    .filter((node) => node.style.display !== 'none' && !node.closest('[style*="display: none"]'))
    .map((node) => node.querySelector('.group-tree__label')?.textContent ?? '');
}

function nodeOf(root: HTMLElement, label: string): HTMLElement | undefined {
  return [...root.querySelectorAll<HTMLElement>('.el-tree-node')].find(
    (node) => node.querySelector('.group-tree__label')?.textContent === label,
  );
}

/** 节点自己的「更多操作」按钮（节点里还嵌着下级节点，取第一个就是它自己的） */
function actionsOf(root: HTMLElement, label: string): HTMLButtonElement | null | undefined {
  return nodeOf(root, label)?.querySelector<HTMLButtonElement>('button[aria-label="更多操作"]');
}

describe('GroupTree', () => {
  afterEach(unmountAll);

  it('shows the tree with top-level departments expanded and highlights the selection', async () => {
    const { root } = mount(GroupTree, { groups, modelValue: 'rd' });
    await flush();
    // 同级按排序值、再按名称（拼音）排
    expect(visibleLabels(root)).toEqual(['研发中心', '产品部', '平台部']);
    expect(nodeOf(root, '研发中心')?.classList.contains('is-current')).toBe(true);
  });

  it('expands the ancestors of the selected department', async () => {
    const { root } = mount(GroupTree, { groups, modelValue: 'infra' });
    await flush();
    expect(visibleLabels(root)).toContain('基础组');
    expect(nodeOf(root, '基础组')?.classList.contains('is-current')).toBe(true);
  });

  it('selects a department on click', async () => {
    const onUpdate = vi.fn();
    const { root } = mount(GroupTree, {
      groups,
      modelValue: 'rd',
      'onUpdate:modelValue': onUpdate,
    });
    await flush();
    nodeOf(root, '产品部')?.querySelector<HTMLElement>('.el-tree-node__content')?.click();
    expect(onUpdate).toHaveBeenCalledWith('product');
  });

  it('filters by name and keeps the path to matches', async () => {
    const { root } = mount(GroupTree, { groups, modelValue: 'rd' });
    await flush();
    const input = root.querySelector<HTMLInputElement>('input[placeholder="部门名称"]');
    expect(input?.getAttribute('aria-label')).toBe('部门名称');
    typeInto(input as HTMLInputElement, '基础');
    await flush();
    expect(visibleLabels(root)).toEqual(['研发中心', '平台部', '基础组']);

    typeInto(input as HTMLInputElement, '不存在');
    await flush();
    expect(root.textContent).toContain('暂无匹配部门');
  });

  it('keeps the expanded nodes when the list is refreshed', async () => {
    const { root, props } = mount(GroupTree, { groups, modelValue: 'rd' });
    await flush();
    nodeOf(root, '平台部')?.querySelector<HTMLElement>('.el-tree-node__expand-icon')?.click();
    await flush();
    expect(visibleLabels(root)).toContain('基础组');

    props.groups = groups.map((item) => ({ ...item }));
    await flush();
    expect(visibleLabels(root)).toContain('基础组');
  });

  it('offers node actions only to department managers', async () => {
    const reader = mount(
      GroupTree,
      { groups, modelValue: 'rd' },
      { permissions: ['iam.group.read'] },
    );
    await flush();
    expect(reader.root.querySelector('button[aria-label="更多操作"]')).toBeNull();
    unmountAll();

    const onCommand = vi.fn();
    const { root } = mount(GroupTree, { groups, modelValue: 'rd', onCommand }, MANAGER);
    await flush();
    const trigger = actionsOf(root, '平台部');
    trigger?.click();
    await flush();
    menuItemOf(trigger, '编辑')?.click();
    expect(onCommand).toHaveBeenCalledWith('edit', groups[1]);
  });

  it('greys out delete for departments with children or members', async () => {
    const { root } = mount(GroupTree, { groups, modelValue: 'infra' }, MANAGER);
    await flush();
    const deletable = (label: string): boolean =>
      menuItemOf(actionsOf(root, label), '删除')?.getAttribute('aria-disabled') === 'false';
    expect(deletable('研发中心')).toBe(false);
    expect(deletable('产品部')).toBe(false);
    expect(deletable('基础组')).toBe(true);
  });
});
