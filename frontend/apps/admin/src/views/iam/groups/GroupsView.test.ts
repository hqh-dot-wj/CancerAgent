import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  deleteGroup,
  type GroupOut,
  listGroupMembers,
  listGroups,
  type MemberOut,
  removeGroupMember,
} from '@/api/groups';
import GroupsView from '../GroupsView.vue';
import { findByText, flush, menuItemOf, mount, unmountAll } from '@/testing';

vi.mock('@/api/groups', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/groups')>()),
  listGroups: vi.fn(),
  deleteGroup: vi.fn(),
  listGroupMembers: vi.fn(),
  removeGroupMember: vi.fn(),
}));

function group(id: string, name: string, parentId: string | null, sortOrder = 0): GroupOut {
  return { id, name, parent_id: parentId, sort_order: sortOrder, member_count: 0 };
}

// 市场部排在研发中心前面（排序值更小）；平台部是研发中心的下级
const groups = [
  group('rd', '研发中心', null, 1),
  group('platform', '平台部', 'rd'),
  group('market', '市场部', null),
];

const READER = { permissions: ['iam.group.read'] };
const MANAGER = { permissions: ['iam.group.read', 'iam.group.manage'] };
const people: MemberOut[] = [
  { id: 'u1', username: 'alice', display_name: '爱丽丝', status: 'active' },
  { id: 'u2', username: 'bob', display_name: '鲍勃', status: 'active' },
];

function deferred<T>() {
  let resolve: (value: T) => void = () => {};
  const promise = new Promise<T>((done) => {
    resolve = done;
  });
  return { promise, resolve };
}

/** 同样的部门，名字可改：模拟重新拉到的新对象 */
function refreshed(marketName = '市场部'): GroupOut[] {
  return groups.map((item) => (item.id === 'market' ? { ...item, name: marketName } : { ...item }));
}

function treeLabels(): string[] {
  return [...document.querySelectorAll('.group-tree__label')].map((node) => node.textContent ?? '');
}

/** 点成员表第 index 行的「移除」，在确认框里确认 */
async function removeMember(index: number): Promise<void> {
  const buttons = document.querySelectorAll<HTMLButtonElement>(
    '.group-members .el-table__body button',
  );
  buttons[index]?.click();
  await flush();
  const box = [...document.querySelectorAll<HTMLElement>('.el-message-box')].at(-1);
  if (box) {
    findByText('移除', 'button', box)?.click();
  }
  await flush();
}

function actionsOf(label: string): HTMLButtonElement | null | undefined {
  const node = [...document.querySelectorAll<HTMLElement>('.el-tree-node')].find(
    (item) => item.querySelector('.group-tree__label')?.textContent === label,
  );
  return node?.querySelector<HTMLButtonElement>('button[aria-label="更多操作"]');
}

describe('GroupsView', () => {
  beforeEach(() => {
    vi.mocked(listGroups).mockReset();
    vi.mocked(listGroups).mockResolvedValue(groups);
    vi.mocked(deleteGroup).mockReset();
    vi.mocked(listGroupMembers).mockReset();
    vi.mocked(listGroupMembers).mockResolvedValue({
      items: [],
      next_cursor: null,
      has_more: false,
      total: 0,
      total_capped: false,
    });
  });

  afterEach(unmountAll);

  it('selects the first top-level department and shows its members', async () => {
    const { root } = mount(GroupsView, {}, READER);
    await flush();
    await flush();

    expect(root.querySelector('h1')?.textContent).toBe('部门');
    expect(root.querySelector('.el-tree-node.is-current .group-tree__label')?.textContent).toBe(
      '市场部',
    );
    expect(root.querySelector('.group-members h2')?.textContent).toBe('市场部');
    expect(vi.mocked(listGroupMembers).mock.calls.at(-1)?.[0]).toBe('market');
    expect(findByText('新建部门')).toBeUndefined();
  });

  it('offers to create the first department when there is none', async () => {
    vi.mocked(listGroups).mockResolvedValue([]);
    const reader = mount(GroupsView, {}, READER);
    await flush();
    expect(reader.root.textContent).toContain('暂无部门');
    expect(findByText('新建部门')).toBeUndefined();
    unmountAll();

    const { root } = mount(GroupsView, {}, MANAGER);
    await flush();
    const buttons = [...root.querySelectorAll('button')].filter(
      (button) => button.textContent?.trim() === '新建部门',
    );
    // 页头一个、空态一个
    expect(buttons).toHaveLength(2);
    (buttons[1] as HTMLButtonElement).click();
    await flush();
    expect(document.querySelector('.el-dialog__title')?.textContent).toBe('新建部门');
  });

  it('shows a retry when loading fails', async () => {
    vi.mocked(listGroups).mockRejectedValueOnce(new TypeError('Failed to fetch'));
    const { root } = mount(GroupsView, {}, READER);
    await flush();
    expect(root.textContent).toContain('加载失败');

    findByText('重试')?.click();
    await flush();
    await flush();
    expect(listGroups).toHaveBeenCalledTimes(2);
    expect(root.querySelector('.el-tree')).not.toBeNull();
  });

  it('deletes an empty department after confirming and reloads the tree', async () => {
    vi.mocked(deleteGroup).mockResolvedValue();
    mount(GroupsView, {}, MANAGER);
    await flush();
    await flush();

    const trigger = actionsOf('市场部');
    trigger?.click();
    await flush();
    menuItemOf(trigger, '删除')?.click();
    await flush();

    const box = document.querySelector('.el-message-box') as HTMLElement;
    expect(box.textContent).toContain(
      '删除「市场部」后，授给它的角色和资源权限会一并清除，且无法恢复。',
    );
    vi.mocked(listGroups).mockResolvedValue(groups.filter((item) => item.id !== 'market'));
    findByText('删除', 'button', box)?.click();
    await flush();
    await flush();

    expect(deleteGroup).toHaveBeenCalledWith('market');
    expect(listGroups).toHaveBeenCalledTimes(2);
    // 删掉的是选中的部门：改选剩下的第一个顶层部门
    expect(document.querySelector('.group-members h2')?.textContent).toBe('研发中心');
  });

  it('opens the form preset under the department for a new sub-department', async () => {
    mount(GroupsView, {}, MANAGER);
    await flush();
    await flush();

    const trigger = actionsOf('研发中心');
    trigger?.click();
    await flush();
    menuItemOf(trigger, '新建子部门')?.click();
    await flush();

    expect(document.querySelector('.el-dialog__title')?.textContent).toBe('新建部门');
    // 上级选择器里预选了研发中心
    expect(document.querySelector('.el-dialog .el-select__placeholder')?.textContent).toBe(
      '研发中心',
    );
  });

  it('stays on the member page after removing someone there', async () => {
    vi.mocked(removeGroupMember).mockResolvedValue();
    vi.mocked(listGroups).mockImplementation(async () => refreshed());
    vi.mocked(listGroupMembers).mockResolvedValue({
      items: people,
      next_cursor: 'c2',
      has_more: true,
      total: 30,
      total_capped: false,
    });
    mount(GroupsView, {}, MANAGER);
    await flush();
    await flush();
    findByText('下一页')?.click();
    await flush();
    vi.mocked(listGroupMembers).mockClear();

    await removeMember(0);
    await flush();

    // 部门列表刷新了（直属人数变了），成员表只重新取当前这一页
    expect(listGroups).toHaveBeenCalledTimes(2);
    expect(vi.mocked(listGroupMembers).mock.calls).toEqual([
      ['market', { q: '', include_descendants: false, cursor: 'c2' }],
    ]);
  });

  it('keeps the newest department list when reloads overlap', async () => {
    vi.mocked(removeGroupMember).mockResolvedValue();
    vi.mocked(listGroupMembers).mockResolvedValue({
      items: people,
      next_cursor: null,
      has_more: false,
      total: 2,
      total_capped: false,
    });
    mount(GroupsView, {}, MANAGER);
    await flush();
    await flush();
    const older = deferred<GroupOut[]>();
    const newer = deferred<GroupOut[]>();
    vi.mocked(listGroups).mockReturnValueOnce(older.promise).mockReturnValueOnce(newer.promise);

    await removeMember(0);
    await removeMember(1);
    newer.resolve(refreshed('市场部（新）'));
    await flush();
    older.resolve(refreshed('市场部（旧）'));
    await flush();

    expect(treeLabels()).toContain('市场部（新）');
    expect(treeLabels()).not.toContain('市场部（旧）');
  });
});
