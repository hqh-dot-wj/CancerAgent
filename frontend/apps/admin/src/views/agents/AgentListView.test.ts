import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createMemoryHistory, createRouter, type Router } from 'vue-router';
import { type AgentListItem, type AgentOut, createAgent, listAgents } from '@/api/agents';
import { ROUTE_NAMES } from '@/router/routes';
import { findByText, flush, mount, typeInto, unmountAll } from '@/testing';
import AgentListView from './AgentListView.vue';

vi.mock('@/api/agents', async (original) => ({
  ...(await original<typeof import('@/api/agents')>()),
  listAgents: vi.fn(),
  createAgent: vi.fn(),
}));

vi.mock('@/api/directory', async (original) => ({
  ...(await original<typeof import('@/api/directory')>()),
  resolveUserNames: async () => [],
}));

const Blank = { render: () => null };
const CREATOR = ['agent.create'];

function page(items: AgentListItem[]) {
  return { items, next_cursor: null, has_more: false, total: items.length, total_capped: false };
}

async function agentRouter(): Promise<Router> {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/agents', name: ROUTE_NAMES.agentList, component: Blank },
      { path: '/agents/:agentId', name: ROUTE_NAMES.agentDetail, component: Blank },
    ],
  });
  await router.push('/agents');
  return router;
}

async function open(permissions: string[]) {
  const router = await agentRouter();
  const mounted = mount(AgentListView, {}, { permissions }, { router });
  await flush();
  return { ...mounted, router };
}

/** 页头的「新建智能体」（空态里也有一个同名按钮） */
function headerCreate(root: HTMLElement): HTMLElement | undefined {
  return findByText('新建智能体', 'button', root.querySelector('.page-header') ?? root);
}

function emptyCreate(root: HTMLElement): HTMLElement | undefined {
  return findByText('新建智能体', 'button', root.querySelector('.empty-state') ?? root);
}

/** 点开类型下拉，选文字相同的那一项 */
async function chooseKind(text: string): Promise<void> {
  document
    .querySelector('[aria-label="类型"]')
    ?.closest<HTMLElement>('.el-select__wrapper')
    ?.click();
  await flush();
  findByText(text, '.el-select-dropdown__item')?.click();
  await flush();
}

describe('AgentListView', () => {
  beforeEach(() => {
    vi.mocked(listAgents).mockResolvedValue(page([]));
  });

  afterEach(() => {
    unmountAll();
    vi.clearAllMocks();
  });

  it('offers creation in the header and the empty state only with agent.create', async () => {
    const creator = await open(CREATOR);
    expect(creator.root.querySelector('h1')?.textContent).toBe('智能体');
    expect(headerCreate(creator.root)).toBeDefined();
    expect(creator.root.querySelector('.empty-state')?.textContent).toContain('暂无智能体');
    expect(emptyCreate(creator.root)).toBeDefined();
    unmountAll();

    const { root } = await open([]);
    expect(root.textContent).toContain('暂无智能体');
    expect(findByText('新建智能体')).toBeUndefined();
  });

  it('passes the name and the type filters to the list from the first page', async () => {
    const { root } = await open(CREATOR);
    expect(listAgents).toHaveBeenLastCalledWith({
      q: undefined,
      kind: undefined,
      cursor: undefined,
    });

    const input = root.querySelector<HTMLInputElement>(
      'input[aria-label="名称"]',
    ) as HTMLInputElement;
    typeInto(input, ' 客服 ');
    input.dispatchEvent(new Event('change'));
    await flush();
    expect(listAgents).toHaveBeenLastCalledWith({ q: '客服', kind: undefined, cursor: undefined });
    // 筛选出来是空的不等于没有智能体：空态不附新建
    expect(emptyCreate(root)).toBeUndefined();

    await chooseKind('任务型');
    expect(listAgents).toHaveBeenLastCalledWith({ q: '客服', kind: 'task', cursor: undefined });
  });

  it('creates an agent and opens its build tab', async () => {
    vi.mocked(createAgent).mockResolvedValue({ id: 'a-new', name: '客服助手' } as AgentOut);
    const { root, router } = await open(CREATOR);
    headerCreate(root)?.click();
    await flush();

    typeInto(
      document.querySelector<HTMLInputElement>('.el-dialog [name="name"]') as HTMLInputElement,
      '客服助手',
    );
    await flush();
    findByText('新建智能体', '.el-dialog button')?.click();

    await vi.waitFor(() => expect(router.currentRoute.value.name).toBe(ROUTE_NAMES.agentDetail));
    expect(router.currentRoute.value.params.agentId).toBe('a-new');
    expect(router.currentRoute.value.query.tab).toBe('build');
    expect(vi.mocked(createAgent).mock.calls[0]?.[0]).toEqual({
      name: '客服助手',
      kind: 'chat',
      description: '',
    });
  });
});
