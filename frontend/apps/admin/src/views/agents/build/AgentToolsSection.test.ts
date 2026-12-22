import { ElForm } from 'element-plus';
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import { type Component, defineComponent, h, markRaw, type PropType } from 'vue';
import type { AgentIoOut, AgentListItem } from '@/api/agents';
import type { UsableModelOut } from '@/api/modelHub';
import { provideTargetCatalog } from '@/components/model';
import { findByText, flush, mount, typeInto, unmountAll } from '@/testing';
import { sampleGraph } from '@/testing/draftEditor';
import { AGENT_ID, agentTools, withTools } from '@/views/agents/bindings/bindingsTesting';
import {
  allDisabled,
  chainGraph,
  fieldError,
  fieldOf,
  inputOf,
  lastCall,
  mountNode,
  stubLayout,
  usableModel,
} from '@/workflow/controls/nodeTesting';
import type { AgentKind, AnyNode, Graph, Issue, NodeConfigOf, NodeOf } from '@/workflow/dsl/types';
import { agentSpec } from '@/workflow/nodes/agent';
import AgentCard from '@/workflow/nodes/agent/AgentCard.vue';
import AgentPanel from '@/workflow/nodes/agent/AgentPanel.vue';
import { resetAgentIo } from '@/workflow/nodes/subflow/agentIo';
import AgentToolsSection from './AgentToolsSection.vue';
import SimpleForm from './SimpleForm.vue';

const listUsableModels = vi.fn();
const listUsableRoutes = vi.fn();
const listAgents = vi.fn();
const getAgentIo = vi.fn();

vi.mock('@/api/modelHub', async (original) => ({
  ...(await original<typeof import('@/api/modelHub')>()),
  listUsableModels: (...args: unknown[]) => listUsableModels(...args),
  listUsableRoutes: (...args: unknown[]) => listUsableRoutes(...args),
}));

vi.mock('@/api/knowledge', async (original) => ({
  ...(await original<typeof import('@/api/knowledge')>()),
  listKnowledgeBases: vi.fn().mockResolvedValue({ items: [], nextCursor: null }),
  getKnowledgeBase: () => Promise.reject(new Error('404')),
}));

vi.mock('@/api/toolBindings', async (original) => ({
  ...(await original<typeof import('@/api/toolBindings')>()),
  listToolBindings: vi.fn().mockResolvedValue([]),
  listHttpCredentials: vi.fn().mockResolvedValue([]),
}));

vi.mock('@/api/agents', async (original) => ({
  ...(await original<typeof import('@/api/agents')>()),
  listAgents: (...args: unknown[]) => listAgents(...args),
  getAgentIo: (...args: unknown[]) => getAgentIo(...args),
}));

type AgentConfig = NodeConfigOf<'agent'>;
type AgentToolItem = NonNullable<AgentConfig['agent_tools']>[number];

const SUMMARY_IO: AgentIoOut = {
  agent_id: 'a-sum',
  version_id: 'v1',
  name: '摘要',
  description: '把长文压成三句话',
  kind: 'task',
  inputs: [],
  outputs: [{ name: 'summary', type: 'string' }],
};

function listed(id: string, name: string): AgentListItem {
  return { id, name, description: '', kind: 'task', my_actions: ['use'] } as AgentListItem;
}

const SUMMARIZE: AgentToolItem = { agent_id: 'a-sum', name: 'summarize', description: '' };

/**
 * 详情页的写法：页面提供使用权目录；form 时外面再包一层 ElForm（它的 disabled 管只读），其余 props 原样传给 inner
 */
const PageHost = defineComponent({
  name: 'PageHost',
  inheritAttrs: false,
  props: {
    inner: { type: Object as PropType<Component>, required: true },
    form: { type: Boolean, default: false },
    disabled: { type: Boolean, default: false },
  },
  setup(props, { attrs }) {
    provideTargetCatalog();
    return () =>
      props.form
        ? h(ElForm, { disabled: props.disabled }, () => h(props.inner, attrs))
        : h(props.inner, attrs);
  },
});

function setup(tools: AgentToolItem[], extra: { disabled?: boolean; issues?: Issue[] } = {}) {
  const onApply = vi.fn();
  const config = { ...agentSpec.defaultConfig({ kind: 'chat' }), agent_tools: tools };
  const host = withTools(PageHost, agentTools());
  const inner = markRaw(AgentToolsSection);
  const mounted = mountNode(host, {
    inner,
    form: true,
    nodeId: 'agent',
    config,
    onApply,
    ...extra,
  });
  return { ...mounted, onApply };
}

function op(path: (string | number)[], value: unknown) {
  return { type: 'node.config', nodeId: 'agent', path, value };
}

function graphWith(kind: AgentKind, agent: Partial<AgentConfig> = {}): Graph {
  const graph = sampleGraph(kind);
  const nodes = graph.nodes?.map((node) =>
    node.id === 'agent' ? { ...node, config: { ...node.config, ...agent } } : node,
  );
  return { ...graph, nodes } as Graph;
}

function modelUnusable(): boolean {
  return document.querySelector('.model-field__target')?.classList.contains('is-unusable') ?? false;
}

describe('AgentToolsSection', () => {
  beforeAll(() => {
    stubLayout();
  });

  beforeEach(() => {
    listUsableModels.mockResolvedValue([
      usableModel('m1'),
      { ...usableModel('m2'), capabilities: ['text', 'tool_call'] } as UsableModelOut,
    ]);
    listUsableRoutes.mockResolvedValue([]);
    listAgents.mockResolvedValue({
      items: [listed(AGENT_ID, '自己'), listed('a-sum', '摘要'), listed('a-faq', '问答')],
    });
    getAgentIo.mockResolvedValue(SUMMARY_IO);
  });

  afterEach(() => {
    unmountAll();
    resetAgentIo();
    vi.clearAllMocks();
  });

  it('starts empty and adds a tool with a fresh function name', async () => {
    const { root, onApply } = setup([]);
    await flush();
    expect(findByText('暂无智能体工具', 'p', root)).toBeDefined();
    findByText('添加', 'button', root)?.click();
    expect(lastCall(onApply)).toEqual(
      op(['agent_tools'], [{ agent_id: '', name: 'agent_1', description: '' }]),
    );
    expect(getAgentIo).not.toHaveBeenCalled();
    expect(listAgents).not.toHaveBeenCalled();
  });

  it('picks the target from usable agents other than this one', async () => {
    const { onApply } = setup([{ agent_id: '', name: 'agent_1', description: '' }]);
    await flush();
    const select = inputOf('目标智能体');
    select?.closest('.el-select')?.querySelector<HTMLElement>('.el-select__wrapper')?.click();
    await vi.waitFor(() => expect(listAgents).toHaveBeenCalled());
    await flush();
    const list = document.getElementById(select?.getAttribute('aria-controls') ?? '');
    const names = [...(list?.querySelectorAll('.agent-target-select__name') ?? [])].map((item) =>
      item.textContent?.trim(),
    );
    expect(names).toEqual(['摘要', '问答']);
    list?.querySelectorAll<HTMLElement>('.el-select-dropdown__item')[0]?.click();
    await flush();
    expect(lastCall(onApply)).toEqual(op(['agent_tools', 0, 'agent_id'], 'a-sum'));
  });

  it('masks the function name and uses the target description as the placeholder', async () => {
    const { root, onApply } = setup([SUMMARIZE]);
    await vi.waitFor(() => {
      expect(root.querySelector('textarea')?.placeholder).toBe('把长文压成三句话');
    });
    expect(inputOf('函数名')?.maxLength).toBe(32);
    expect(root.querySelector('textarea')?.maxLength).toBe(500);
    typeInto(inputOf('函数名')!, '1Look Up__Orders!');
    expect(lastCall(onApply)).toEqual(op(['agent_tools', 0, 'name'], 'lookup_orders'));
    typeInto(root.querySelector('textarea')!, '给出要点');
    expect(lastCall(onApply)).toEqual(op(['agent_tools', 0, 'description'], '给出要点'));
  });

  it('removes a tool and stops adding at ten', async () => {
    const two = setup([SUMMARIZE, { agent_id: 'a-faq', name: 'faq', description: '' }]);
    await flush();
    two.root.querySelectorAll<HTMLButtonElement>('button[aria-label="删除"]')[0]?.click();
    expect(lastCall(two.onApply)).toEqual(
      op(['agent_tools'], [{ agent_id: 'a-faq', name: 'faq', description: '' }]),
    );
    unmountAll();

    const full = Array.from({ length: 10 }, (_, i) => ({ ...SUMMARIZE, name: `t${i}` }));
    const { root } = setup(full);
    await flush();
    expect(findByText('添加', 'button', root)?.hasAttribute('disabled')).toBe(true);
  });

  it('shows the format and duplicate issues on their fields', async () => {
    const issue = (code: Issue['code'], path: string): Issue => ({
      code,
      level: 'error',
      message: 'x',
      node_id: 'agent',
      path,
      params: { name: 'summarize' },
    });
    setup([SUMMARIZE, SUMMARIZE], {
      issues: [
        issue('NAME_DUPLICATE', '/config/agent_tools/1/name'),
        issue('FIELD_INVALID', '/config/agent_tools/1/agent_id'),
      ],
    });
    await vi.waitFor(() => {
      expect(fieldError('agent', '/config/agent_tools/1/name')).not.toBe('');
    });
    expect(fieldError('agent', '/config/agent_tools/1/agent_id')).not.toBe('');
    expect(fieldError('agent', '/config/agent_tools/0/name')).toBe('');
  });

  it('is read-only when disabled', async () => {
    const { root, onApply } = setup([SUMMARIZE], { disabled: true });
    await flush();
    expect(allDisabled(root)).toBe(true);
    findByText('添加', 'button', root)?.click();
    expect(onApply).not.toHaveBeenCalled();
  });

  it('the simple form and the canvas panel both have the group; it needs a tool-calling model', async () => {
    const model = { model_or_route: 'm1', params: {} };
    const graph = graphWith('task', { model, agent_tools: [SUMMARIZE] });
    const { props } = mount(PageHost, { inner: markRaw(SimpleForm), graph, onApply: vi.fn() });
    await vi.waitFor(() => expect(modelUnusable()).toBe(true));
    expect(fieldOf('agent', '/config/agent_tools/0/name')).not.toBeNull();
    props.graph = graphWith('task', { model: { ...model, model_or_route: 'm2' } });
    await flush();
    expect(modelUnusable()).toBe(false);
    unmountAll();

    const START: AnyNode = { id: 'start', type: 'start', title: '', config: { inputs: [] } };
    const config = { ...agentSpec.defaultConfig({ kind: 'chat' }), agent_tools: [SUMMARIZE] };
    const node: NodeOf<'agent'> = { id: 'agent_2', type: 'agent', title: '', config };
    mountNode(AgentPanel, {
      graph: chainGraph('chat', [START, node]),
      node,
      disabled: false,
      onApply: vi.fn(),
    });
    await flush();
    const groups = [...document.querySelectorAll('.field-group__title')].map(
      (title) => title.textContent?.trim() ?? '',
    );
    expect(groups.indexOf('智能体工具')).toBe(groups.indexOf('知识库') + 1);
    expect(fieldOf('agent_2', '/config/agent_tools/0/agent_id')).not.toBeNull();
  });

  it('the agent card counts agent tools with the tools', async () => {
    const config = { ...agentSpec.defaultConfig({ kind: 'chat' }), tool_binding_ids: ['b1'] };
    const node: NodeOf<'agent'> = {
      id: 'agent',
      type: 'agent',
      title: '',
      config: { ...config, agent_tools: [SUMMARIZE] },
    };
    const { root } = mountNode(AgentCard, { node, kind: 'chat' });
    await flush();
    const tags = [...root.querySelectorAll('.summary-tags__tag')].map((tag) =>
      tag.textContent?.trim(),
    );
    expect(tags).toContain('工具 2');
  });
});
