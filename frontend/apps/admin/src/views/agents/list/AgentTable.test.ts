import { formatDateTime } from '@agent-platform/shared';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createMemoryHistory, createRouter, type Router } from 'vue-router';
import type { AgentListItem } from '@/api/agents';
import { resolveUserNames, type UserNameOut } from '@/api/directory';
import { useCursorList } from '@/composables/useCursorList';
import { resetUserNames } from '@/composables/useUserNames';
import { ROUTE_NAMES } from '@/router/routes';
import { findByText, flush, mount, probeTableColumns, unmountAll } from '@/testing';
import AgentTable from './AgentTable.vue';

vi.mock('@/api/directory', async (original) => ({
  ...(await original<typeof import('@/api/directory')>()),
  resolveUserNames: vi.fn(),
}));

const Blank = { render: () => null };
const UPDATED_AT = '2026-12-22T02:00:00Z';
const ALICE = { id: 'u-alice', display_name: '张三', username: 'alice', status: 'active' };

function agent(overrides: Partial<AgentListItem> = {}): AgentListItem {
  return {
    id: 'a1',
    name: '客服助手',
    description: '回答退货问题',
    kind: 'chat',
    owner_id: ALICE.id,
    current_version: null,
    has_unpublished_changes: true,
    updated_at: UPDATED_AT,
    my_actions: ['view'],
    ...overrides,
  };
}

function page(items: AgentListItem[]) {
  return { items, next_cursor: null, has_more: false, total: items.length, total_capped: false };
}

async function open(items: AgentListItem[], creatable = false) {
  const router: Router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/agents', name: ROUTE_NAMES.agentList, component: Blank },
      { path: '/agents/:agentId', name: ROUTE_NAMES.agentDetail, component: Blank },
    ],
  });
  await router.push('/agents');
  const onCreate = vi.fn();
  const list = useCursorList(async () => page(items));
  const mounted = mount(AgentTable, { list, creatable, onCreate }, {}, { router });
  await flush();
  return { ...mounted, onCreate };
}

function rows(root: HTMLElement): string[][] {
  return [...root.querySelectorAll('.el-table__body tr')].map((row) =>
    [...row.querySelectorAll('td')].map((cell) => cell.textContent?.replace(/\s+/g, ' ').trim()),
  ) as string[][];
}

describe('AgentTable', () => {
  beforeEach(() => {
    resetUserNames();
    vi.mocked(resolveUserNames).mockResolvedValue([ALICE as UserNameOut]);
  });

  afterEach(() => {
    unmountAll();
    vi.clearAllMocks();
  });

  it('renders every column without throwing on partial rows', async () => {
    await open([agent()]);
    const probe = probeTableColumns();
    expect(probe.failures).toEqual([]);
    expect(probe.probed).toBe(5);
  });

  it('shows the type, the version and its changes, the owner and the update time', async () => {
    const published = { id: 'v3', version: 3, published_at: UPDATED_AT };
    const { root } = await open([
      agent(),
      agent({ id: 'a2', kind: 'task', current_version: published }),
      agent({ id: 'a3', current_version: published, has_unpublished_changes: false }),
    ]);
    await vi.waitFor(() => expect(root.textContent).toContain('张三'));
    const time = formatDateTime(UPDATED_AT);
    expect(rows(root)).toEqual([
      ['客服助手回答退货问题', '对话型', '未发布', '张三', time],
      ['客服助手回答退货问题', '任务型', 'v3 有修改', '张三', time],
      ['客服助手回答退货问题', '对话型', 'v3', '张三', time],
    ]);
    expect(resolveUserNames).toHaveBeenCalledWith([ALICE.id]);
    expect(root.querySelector('a.agent-table__name')?.getAttribute('href')).toBe('/agents/a1');
  });

  it('offers creation in the empty state only when creatable', async () => {
    const { root, onCreate } = await open([], true);
    expect(root.textContent).toContain('暂无智能体');
    findByText('新建智能体', 'button', root)?.click();
    expect(onCreate).toHaveBeenCalledTimes(1);
    unmountAll();

    const plain = await open([], false);
    expect(plain.root.textContent).toContain('暂无智能体');
    expect(findByText('新建智能体', 'button', plain.root)).toBeUndefined();
  });
});
