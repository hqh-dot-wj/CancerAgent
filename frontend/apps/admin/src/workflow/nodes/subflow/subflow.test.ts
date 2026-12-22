import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { AgentIoOut, AgentListItem } from '@/api/agents';
import { findByText, flush, typeInto, unmountAll } from '@/testing';
import { problem } from '@/views/agents/debug/testing/fixtures';
import { newFieldDecl } from '@/workflow/controls/fieldDecl';
import {
  allDisabled,
  chainGraph,
  fieldError,
  fieldOf,
  inputOf,
  lastCall,
  mountNode,
} from '@/workflow/controls/nodeTesting';
import type { AnyNode, NodeConfigOf, NodeOf } from '@/workflow/dsl/types';
import { resetAgentIo } from './agentIo';
import SubflowCard from './SubflowCard.vue';
import SubflowPanel from './SubflowPanel.vue';

const listUsableModels = vi.fn();
const listUsableRoutes = vi.fn();
const listAgents = vi.fn();
const getAgentIo = vi.fn();

vi.mock('@/api/modelHub', async (original) => ({
  ...(await original<typeof import('@/api/modelHub')>()),
  listUsableModels: (...args: unknown[]) => listUsableModels(...args),
  listUsableRoutes: (...args: unknown[]) => listUsableRoutes(...args),
}));

vi.mock('@/api/agents', async (original) => ({
  ...(await original<typeof import('@/api/agents')>()),
  listAgents: (...args: unknown[]) => listAgents(...args),
  getAgentIo: (...args: unknown[]) => getAgentIo(...args),
}));

type SubflowConfig = NodeConfigOf<'subflow'>;

const SUMMARY_IO: AgentIoOut = {
  agent_id: 'a-sum',
  version_id: 'v1',
  name: '摘要',
  description: '把长文压成三句话',
  kind: 'task',
  inputs: [
    { ...newFieldDecl('doc', 'string'), label: '原文', required: true },
    newFieldDecl('limit', 'number'),
  ],
  outputs: [
    { name: 'summary', type: 'string' },
    { name: 'score', type: 'number' },
  ],
};

const CHAT_IO: AgentIoOut = {
  agent_id: 'a-chat',
  version_id: 'v2',
  name: '客服',
  description: '',
  kind: 'chat',
  inputs: [{ ...newFieldDecl('query', 'string'), required: true }],
  outputs: [{ name: 'text', type: 'string' }],
};

const IOS: Record<string, AgentIoOut> = { 'a-sum': SUMMARY_IO, 'a-chat': CHAT_IO };

function listed(io: AgentIoOut): AgentListItem {
  return {
    id: io.agent_id,
    name: io.name,
    description: io.description,
    kind: io.kind,
    current_version: null,
    has_unpublished_changes: false,
    my_actions: ['use'],
    owner_id: 'u1',
    updated_at: '2026-12-22T02:00:00Z',
  } as AgentListItem;
}

const START: AnyNode = { id: 'start', type: 'start', title: '', config: { inputs: [] } };

function subflow(config?: Partial<SubflowConfig>): NodeOf<'subflow'> {
  return {
    id: 'sub',
    type: 'subflow',
    title: '',
    ...(config ? { config: { agent_id: '', inputs: {}, output_fields: [], ...config } } : {}),
  };
}

function setupPanel(node: NodeOf<'subflow'>, disabled = false) {
  const onApply = vi.fn();
  const graph = chainGraph('chat', [START, node]);
  const mounted = mountNode(SubflowPanel, { graph, node, disabled, onApply });
  return { ...mounted, onApply };
}

function op(path: (string | number)[], value: unknown) {
  return { type: 'node.config', nodeId: 'sub', path, value };
}

/** 打开目标的下拉（打开时搜一页），点名字为 name 的一项 */
async function pickAgent(name: string): Promise<void> {
  const select = inputOf('目标智能体');
  select?.closest('.el-select')?.querySelector<HTMLElement>('.el-select__wrapper')?.click();
  await vi.waitFor(() => expect(listAgents).toHaveBeenCalled());
  await flush();
  const list = document.getElementById(select?.getAttribute('aria-controls') ?? '');
  const items = [...(list?.querySelectorAll<HTMLElement>('.el-select-dropdown__item') ?? [])];
  const nameOf = (item: HTMLElement) =>
    item.querySelector('.agent-target-select__name')?.textContent?.trim();
  items.find((item) => nameOf(item) === name)?.click();
  await flush();
}

const SUMMARY_FIELDS: NonNullable<SubflowConfig['output_fields']> = [
  { name: 'summary', type: 'string' },
  { name: 'score', type: 'number' },
];

describe('subflow node', () => {
  beforeEach(() => {
    listUsableModels.mockResolvedValue([]);
    listUsableRoutes.mockResolvedValue([]);
    listAgents.mockResolvedValue({ items: [listed(SUMMARY_IO), listed(CHAT_IO)] });
    getAgentIo.mockImplementation((id: string) =>
      IOS[id] ? Promise.resolve(IOS[id]) : Promise.reject(problem(404, 'AGENT_NOT_FOUND')),
    );
  });

  afterEach(() => {
    unmountAll();
    resetAgentIo();
    vi.clearAllMocks();
  });

  it('card shows the target name, or its id until known', async () => {
    const { root } = mountNode(SubflowCard, {
      node: subflow({ agent_id: 'a-sum' }),
      kind: 'chat',
    });
    await vi.waitFor(() => expect(root.textContent?.trim()).toBe('摘要'));
    unmountAll();
    const gone = mountNode(SubflowCard, { node: subflow({ agent_id: 'a-gone' }), kind: 'chat' });
    await flush();
    expect(gone.root.textContent?.trim()).toBe('a-gone');
    expect(getAgentIo).toHaveBeenCalledTimes(2);
  });

  it('searches usable published agents and writes the whole config once the io is back', async () => {
    const { onApply } = setupPanel(subflow());
    await flush();
    expect(listAgents).not.toHaveBeenCalled();
    await pickAgent('摘要');
    expect(listAgents).toHaveBeenCalledWith(
      expect.objectContaining({ action: 'use', published: true }),
      expect.any(AbortSignal),
    );
    await vi.waitFor(() => expect(onApply).toHaveBeenCalled());
    expect(getAgentIo).toHaveBeenCalledWith('a-sum');
    expect(lastCall(onApply)).toEqual(
      op([], { agent_id: 'a-sum', inputs: {}, output_fields: SUMMARY_FIELDS }),
    );
  });

  it('lists the inputs of a task target and stars the required ones', async () => {
    const node = subflow({ agent_id: 'a-sum', output_fields: SUMMARY_FIELDS });
    const { onApply } = setupPanel(node);
    await vi.waitFor(() => expect(fieldOf('sub', '/config/inputs/doc')).not.toBeNull());
    expect(fieldOf('sub', '/config/inputs/doc')?.classList.contains('is-required')).toBe(true);
    expect(fieldOf('sub', '/config/inputs/limit')?.classList.contains('is-required')).toBe(false);
    typeInto(inputOf('原文')!, '一段长文');
    expect(lastCall(onApply)).toEqual(op(['inputs', 'doc'], { value: '一段长文' }));
    // 输出和目标当前版本一致：不标
    expect(fieldError('sub', '/config/output_fields')).toBe('');
  });

  it('a chat target only takes the user question', async () => {
    const node = subflow({ agent_id: 'a-chat', output_fields: [{ name: 'text', type: 'string' }] });
    const { root } = setupPanel(node);
    await vi.waitFor(() => expect(fieldOf('sub', '/config/inputs/query')).not.toBeNull());
    const labels = [...root.querySelectorAll('[data-issue-path^="/config/inputs/"]')].map((item) =>
      item.querySelector('.el-form-item__label')?.textContent?.trim(),
    );
    expect(labels).toEqual(['用户问题']);
  });

  it('marks changed outputs in place and refreshes them from the current version', async () => {
    const node = subflow({
      agent_id: 'a-sum',
      inputs: { doc: { value: '原文' }, gone: { value: 1 } },
      output_fields: [{ name: 'summary', type: 'string' }],
    });
    const { root, onApply } = setupPanel(node);
    await vi.waitFor(() => {
      expect(fieldError('sub', '/config/output_fields')).toBe('子流程的输出变了，刷新后再发布');
    });
    // 目标已经没有的旧输入只能删
    const gone = fieldOf('sub', '/config/inputs/gone');
    gone?.querySelector<HTMLButtonElement>('button[aria-label="删除"]')?.click();
    expect(lastCall(onApply)).toEqual(op(['inputs', 'gone'], undefined));

    findByText('刷新', 'button', root)?.click();
    await vi.waitFor(() => expect(getAgentIo).toHaveBeenCalledTimes(2));
    await vi.waitFor(() => {
      expect(lastCall(onApply)).toEqual(
        op([], {
          agent_id: 'a-sum',
          inputs: { doc: { value: '原文' } },
          output_fields: SUMMARY_FIELDS,
        }),
      );
    });
  });

  it('marks a target that cannot be found', async () => {
    const { root } = setupPanel(subflow({ agent_id: 'a-gone' }));
    await vi.waitFor(() => {
      expect(fieldError('sub', '/config/agent_id')).toBe('子流程的智能体不存在');
    });
    expect(root.querySelector('.agent-target-select')?.classList.contains('is-unusable')).toBe(
      true,
    );
    expect(inputOf('目标智能体')?.closest('.el-select')?.textContent).toContain('a-gone');
  });

  it('cannot refresh before a target is picked and is read-only when disabled', async () => {
    const empty = setupPanel(subflow());
    await flush();
    expect(findByText('刷新', 'button', empty.root)?.hasAttribute('disabled')).toBe(true);
    unmountAll();

    const node = subflow({ agent_id: 'a-sum', output_fields: SUMMARY_FIELDS });
    const { root, onApply } = setupPanel(node, true);
    await vi.waitFor(() => expect(fieldOf('sub', '/config/inputs/doc')).not.toBeNull());
    expect(allDisabled(root)).toBe(true);
    findByText('刷新', 'button', root)?.click();
    expect(onApply).not.toHaveBeenCalled();
  });
});
