import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { type GroupOut, listGroupMembers, type MemberOut, removeGroupMember } from '@/api/groups';
import GroupMembers from './GroupMembers.vue';
import {
  findByText,
  flush,
  ME_ID,
  mount,
  probeTableColumns,
  typeInto,
  unmountAll,
} from '@/testing';

vi.mock('@/api/groups', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/groups')>()),
  listGroupMembers: vi.fn(),
  removeGroupMember: vi.fn(),
}));

const rd: GroupOut = {
  id: 'rd',
  name: '研发中心',
  parent_id: null,
  sort_order: 0,
  member_count: 0,
};
const platform: GroupOut = {
  id: 'platform',
  name: '平台部',
  parent_id: 'rd',
  sort_order: 0,
  member_count: 2,
};
const members: MemberOut[] = [
  { id: 'u1', username: 'alice', display_name: '爱丽丝', status: 'active' },
  { id: 'u2', username: 'bob', display_name: '鲍勃', status: 'disabled' },
  { id: ME_ID, username: 'me', display_name: '我', status: 'active' },
];

const READER = { permissions: ['iam.group.read'] };
const MANAGER = { permissions: ['iam.group.read', 'iam.group.manage', 'iam.directory.read'] };

function rows(): string[][] {
  return [...document.querySelectorAll('.el-table__body tr')].map((row) =>
    [...row.querySelectorAll('td')].map((cell) => cell.textContent?.trim() ?? ''),
  );
}

function lastQuery() {
  return vi.mocked(listGroupMembers).mock.calls.at(-1);
}

describe('GroupMembers', () => {
  beforeEach(() => {
    vi.mocked(listGroupMembers).mockReset();
    vi.mocked(listGroupMembers).mockResolvedValue({
      items: members,
      next_cursor: null,
      has_more: false,
      total: members.length,
      total_capped: false,
    });
    vi.mocked(removeGroupMember).mockReset();
  });

  afterEach(unmountAll);

  it('lists the direct members of the selected department under its full path', async () => {
    const { root } = mount(GroupMembers, { group: platform, groups: [rd, platform] }, READER);
    await flush();

    expect(root.querySelector('h2')?.textContent).toBe('研发中心 / 平台部');
    expect(lastQuery()).toEqual([
      'platform',
      { q: '', include_descendants: false, cursor: undefined },
    ]);
    expect(rows()).toEqual([
      ['爱丽丝', 'alice', '正常'],
      ['鲍勃', 'bob', '已停用'],
      ['我', 'me', '正常'],
    ]);
    expect(root.textContent).toContain('共 3 条');
    // 只读：没有添加和移除
    expect(findByText('添加成员')).toBeUndefined();
    expect(findByText('移除')).toBeUndefined();
  });

  it('removes a member after confirming, but never yourself', async () => {
    vi.mocked(removeGroupMember).mockResolvedValue();
    const onChanged = vi.fn();
    mount(GroupMembers, { group: platform, groups: [rd, platform], onChanged }, MANAGER);
    await flush();

    const removeButtons = [...document.querySelectorAll('.el-table__body button')];
    expect(removeButtons.map((button) => button.textContent?.trim())).toEqual(['移除', '移除']);
    (removeButtons[1] as HTMLButtonElement).click();
    await flush();

    const box = document.querySelector('.el-message-box') as HTMLElement;
    expect(box.textContent).toContain('移出后，鲍勃 将失去「平台部」授予的角色和资源权限。');
    findByText('移除', 'button', box)?.click();
    await flush();

    expect(removeGroupMember).toHaveBeenCalledWith('platform', 'u2');
    expect(onChanged).toHaveBeenCalled();
    expect(listGroupMembers).toHaveBeenCalledTimes(2);
  });

  it('includes sub-departments on request and then offers no removal', async () => {
    const { root } = mount(GroupMembers, { group: platform, groups: [rd, platform] }, MANAGER);
    await flush();
    root.querySelector<HTMLElement>('.el-switch')?.click();
    await flush();

    expect(lastQuery()).toEqual([
      'platform',
      { q: '', include_descendants: true, cursor: undefined },
    ]);
    expect(findByText('移除')).toBeUndefined();
    expect(findByText('添加成员')).toBeDefined();
  });

  it('searches by name or username after a short pause', async () => {
    const { root } = mount(GroupMembers, { group: platform, groups: [rd, platform] }, READER);
    await flush();
    const input = root.querySelector<HTMLInputElement>('input[placeholder="姓名或用户名"]');
    typeInto(input as HTMLInputElement, ' 爱 ');
    await flush();
    expect(listGroupMembers).toHaveBeenCalledTimes(1);

    await vi.waitFor(() =>
      expect(lastQuery()).toEqual([
        'platform',
        { q: '爱', include_descendants: false, cursor: undefined },
      ]),
    );
  });

  it('reloads when another department is selected', async () => {
    const { props } = mount(GroupMembers, { group: platform, groups: [rd, platform] }, READER);
    await flush();
    props.group = rd;
    await flush();
    expect(lastQuery()?.[0]).toBe('rd');
  });

  it('needs the directory permission to add members', async () => {
    mount(
      GroupMembers,
      { group: platform, groups: [rd, platform] },
      { permissions: ['iam.group.read', 'iam.group.manage'] },
    );
    await flush();
    expect(findByText('添加成员')).toBeUndefined();
    expect(findByText('移除')).toBeDefined();
  });

  it('shows the empty state', async () => {
    vi.mocked(listGroupMembers).mockResolvedValue({
      items: [],
      next_cursor: null,
      has_more: false,
      total: 0,
      total_capped: false,
    });
    const { root } = mount(GroupMembers, { group: platform, groups: [rd, platform] }, READER);
    await flush();
    expect(root.textContent).toContain('暂无成员');
  });

  it('stays on the current page when the department object is refreshed', async () => {
    vi.mocked(listGroupMembers).mockResolvedValue({
      items: members,
      next_cursor: 'c2',
      has_more: true,
      total: 30,
      total_capped: false,
    });
    const { props } = mount(GroupMembers, { group: platform, groups: [rd, platform] }, READER);
    await flush();
    findByText('下一页')?.click();
    await flush();
    expect(lastQuery()?.[1]?.cursor).toBe('c2');

    // 父组件重新拉了部门列表：同一个部门换成了新对象
    props.group = { ...platform, member_count: 1 };
    await flush();
    expect(listGroupMembers).toHaveBeenCalledTimes(2);
    expect(findByText('上一页')?.hasAttribute('disabled')).toBe(false);
  });

  it('names the search box and the switch for screen readers', async () => {
    const { root } = mount(GroupMembers, { group: platform, groups: [rd, platform] }, READER);
    await flush();

    expect(root.querySelector('input[aria-label="姓名或用户名"]')).not.toBeNull();
    expect(root.querySelector('[role="switch"]')?.getAttribute('aria-label')).toBe('含下级部门');
  });

  it('renders every column for a row without fields', async () => {
    mount(GroupMembers, { group: platform, groups: [rd, platform] }, MANAGER);
    await flush();

    const probe = probeTableColumns();
    expect(probe.failures).toEqual([]);
    expect(probe.probed).toBeGreaterThan(0);
  });
});
