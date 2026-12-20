import { describe, expect, it } from 'vitest';
import { buildGroupTree, type GroupLike, groupPath, subtreeIds } from './groupTree';

function group(id: string, name: string, parentId: string | null, sortOrder = 0): GroupLike {
  return { id, name, parent_id: parentId, sort_order: sortOrder };
}

// 研发中心 ─┬─ 平台部 ── 基础组
//           └─ 产品部
// 市场部（排序值更小，排在研发中心前面）
const groups = [
  group('rd', '研发中心', null, 1),
  group('platform', '平台部', 'rd', 1),
  group('product', '产品部', 'rd', 0),
  group('infra', '基础组', 'platform'),
  group('market', '市场部', null, 0),
];

describe('buildGroupTree', () => {
  it('nests children under parents, ordered by sort order then name', () => {
    const tree = buildGroupTree(groups);
    expect(tree.map((node) => node.label)).toEqual(['市场部', '研发中心']);
    const rd = tree[1];
    expect(rd?.children.map((node) => node.label)).toEqual(['产品部', '平台部']);
    expect(rd?.children[1]?.children.map((node) => node.value)).toEqual(['infra']);
  });

  it('marks disabled nodes but keeps them in the tree', () => {
    const tree = buildGroupTree(groups, new Set(['platform', 'infra']));
    const platform = tree[1]?.children[1];
    expect(platform?.disabled).toBe(true);
    expect(platform?.children[0]?.disabled).toBe(true);
    expect(tree[1]?.disabled).toBe(false);
  });

  it('treats groups whose parent is missing as top level', () => {
    const tree = buildGroupTree([group('orphan', '孤儿部', 'gone')]);
    expect(tree.map((node) => node.value)).toEqual(['orphan']);
  });

  it('places each group once even if the data contains a cycle', () => {
    const cyclic = [group('a', '甲', 'b'), group('b', '乙', 'a'), group('root', '根', null)];
    expect(buildGroupTree(cyclic).map((node) => node.value)).toEqual(['root']);
  });
});

describe('subtreeIds', () => {
  it('returns the group and all of its descendants', () => {
    expect([...subtreeIds(groups, 'rd')].sort()).toEqual(['infra', 'platform', 'product', 'rd']);
    expect([...subtreeIds(groups, 'infra')]).toEqual(['infra']);
  });
});

describe('groupPath', () => {
  it('joins the names from the top level down', () => {
    expect(groupPath(groups, 'infra')).toBe('研发中心 / 平台部 / 基础组');
    expect(groupPath(groups, 'market')).toBe('市场部');
    expect(groupPath(groups, 'missing')).toBe('');
  });
});
