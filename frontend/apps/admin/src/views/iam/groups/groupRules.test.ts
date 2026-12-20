import { describe, expect, it } from 'vitest';
import type { GroupOut } from '@/api/groups';
import {
  ancestorIds,
  groupCreateInput,
  groupFormOf,
  groupUpdatePatch,
  isGroupDeletable,
  matchesGroupName,
  pickSelectedGroup,
} from './groupRules';

function group(id: string, parentId: string | null, extra: Partial<GroupOut> = {}): GroupOut {
  return { id, name: id, parent_id: parentId, sort_order: 0, member_count: 0, ...extra };
}

// rd ─┬─ platform ── infra
//     └─ product（有 2 名直属成员）
// market（排序值更小，排在 rd 前面）
const groups = [
  group('rd', null, { sort_order: 1 }),
  group('platform', 'rd'),
  group('product', 'rd', { member_count: 2 }),
  group('infra', 'platform'),
  group('market', null),
];

describe('pickSelectedGroup', () => {
  it('keeps the current selection while it still exists', () => {
    expect(pickSelectedGroup(groups, 'infra')).toBe('infra');
  });

  it('falls back to the first top-level group in tree order', () => {
    expect(pickSelectedGroup(groups, '')).toBe('market');
    expect(pickSelectedGroup(groups, 'deleted')).toBe('market');
  });

  it('selects nothing when there are no groups', () => {
    expect(pickSelectedGroup([], 'rd')).toBe('');
  });
});

describe('isGroupDeletable', () => {
  it('allows deleting an empty leaf', () => {
    expect(isGroupDeletable(groups, 'infra')).toBe(true);
    expect(isGroupDeletable(groups, 'market')).toBe(true);
  });

  it('refuses groups with sub-groups or direct members', () => {
    expect(isGroupDeletable(groups, 'rd')).toBe(false);
    expect(isGroupDeletable(groups, 'platform')).toBe(false);
    expect(isGroupDeletable(groups, 'product')).toBe(false);
  });

  it('refuses unknown groups', () => {
    expect(isGroupDeletable(groups, 'missing')).toBe(false);
  });
});

describe('ancestorIds', () => {
  it('walks up from the direct parent', () => {
    expect(ancestorIds(groups, 'infra')).toEqual(['platform', 'rd']);
    expect(ancestorIds(groups, 'rd')).toEqual([]);
    expect(ancestorIds(groups, 'missing')).toEqual([]);
  });

  it('stops on cycles and missing parents', () => {
    expect(ancestorIds([group('a', 'b'), group('b', 'a')], 'a')).toEqual(['b', 'a']);
    expect(ancestorIds([group('orphan', 'gone')], 'orphan')).toEqual([]);
  });
});

describe('matchesGroupName', () => {
  it('shows everything for a blank keyword', () => {
    expect(matchesGroupName('  ', '平台部')).toBe(true);
  });

  it('matches part of the name, ignoring case', () => {
    expect(matchesGroupName('平台', '平台部')).toBe(true);
    expect(matchesGroupName('ops', 'DevOps')).toBe(true);
    expect(matchesGroupName('市场', '平台部')).toBe(false);
  });
});

describe('group form', () => {
  it('starts empty under the given parent when creating', () => {
    expect(groupFormOf(undefined, 'rd')).toEqual({ name: '', parent: ['rd'], sortOrder: 0 });
    expect(groupFormOf()).toEqual({ name: '', parent: [], sortOrder: 0 });
  });

  it('copies the group when editing', () => {
    const infra = group('infra', 'platform', { name: '基础组', sort_order: 5 });
    expect(groupFormOf(infra)).toEqual({ name: '基础组', parent: ['platform'], sortOrder: 5 });
    expect(groupFormOf(group('rd', null)).parent).toEqual([]);
  });

  it('builds the create body with a trimmed name and a null parent for top level', () => {
    expect(groupCreateInput({ name: ' 平台部 ', parent: [], sortOrder: 2 })).toEqual({
      name: '平台部',
      parent_id: null,
      sort_order: 2,
    });
    expect(groupCreateInput({ name: '基础组', parent: ['rd'], sortOrder: 0 }).parent_id).toBe('rd');
  });
});

describe('groupUpdatePatch', () => {
  const infra = group('infra', 'platform', { name: '基础组', sort_order: 5 });

  it('sends nothing when nothing changed', () => {
    expect(groupUpdatePatch(infra, groupFormOf(infra))).toEqual({});
    expect(groupUpdatePatch(infra, { ...groupFormOf(infra), name: ' 基础组 ' })).toEqual({});
  });

  it('sends only the changed fields', () => {
    expect(
      groupUpdatePatch(infra, { name: '基础平台组', parent: ['platform'], sortOrder: 1 }),
    ).toEqual({ name: '基础平台组', sort_order: 1 });
  });

  it('moves under another parent', () => {
    expect(groupUpdatePatch(infra, { ...groupFormOf(infra), parent: ['rd'] })).toEqual({
      parent_id: 'rd',
    });
  });

  it('sends an explicit null to move to the top level', () => {
    const patch = groupUpdatePatch(infra, { ...groupFormOf(infra), parent: [] });
    expect(patch).toEqual({ parent_id: null });
    expect('parent_id' in patch).toBe(true);
  });
});
