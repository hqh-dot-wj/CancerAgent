import { ElForm } from 'element-plus';
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import { type Component, defineComponent, h, markRaw, type PropType } from 'vue';
import type { UsableModelOut } from '@/api/modelHub';
import { provideTargetCatalog } from '@/components/model';
import { flush, mount, unmountAll } from '@/testing';
import { sampleGraph } from '@/testing/draftEditor';
import { agentTools, binding, withTools } from '@/views/agents/bindings/bindingsTesting';
import type { AgentTools } from '@/views/agents/bindings/useAgentTools';
import {
  chainGraph,
  lastCall,
  mountNode,
  stubLayout,
  usableModel,
} from '@/workflow/controls/nodeTesting';
import type { AgentKind, AnyNode, Graph, NodeConfigOf, NodeOf } from '@/workflow/dsl/types';
import { agentSpec } from '@/workflow/nodes/agent';
import AgentPanel from '@/workflow/nodes/agent/AgentPanel.vue';
import SimpleForm from './SimpleForm.vue';
import ToolsSection from './ToolsSection.vue';

const listUsableModels = vi.fn();
const listUsableRoutes = vi.fn();
const listToolBindings = vi.fn();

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
  listToolBindings: (...args: unknown[]) => listToolBindings(...args),
  listHttpCredentials: vi.fn().mockResolvedValue([]),
}));

type AgentConfig = NodeConfigOf<'agent'>;

const ORDERS = binding('b1', { tool: { ...binding('b1').tool, name: '订单' } });
const PAY = binding('b2', { tool: { ...binding('b2').tool, name: '支付' } });

/** 只能对话的模型；能调工具的另给 */
function plainModel(): UsableModelOut {
  return usableModel('m1');
}

function toolModel(): UsableModelOut {
  return { ...usableModel('m2'), capabilities: ['text', 'tool_call'] } as UsableModelOut;
}

/** 详情页的写法：页面提供使用权目录（和工具上下文，由 withTools 包在 inner 外）；form 时外面再包一层 ElForm */
const PageHost = defineComponent({
  name: 'PageHost',
  inheritAttrs: false,
  props: {
    inner: { type: Object as PropType<Component>, required: true },
    form: { type: Boolean, default: false },
  },
  setup(props, { attrs }) {
    provideTargetCatalog();
    return () =>
      props.form ? h(ElForm, null, () => h(props.inner, attrs)) : h(props.inner, attrs);
  },
});

function page(component: Component, tools: AgentTools | null): Component {
  return markRaw(tools ? withTools(component, tools) : component);
}

function graphWith(kind: AgentKind, agent: Partial<AgentConfig> = {}): Graph {
  const graph = sampleGraph(kind);
  const nodes = graph.nodes?.map((node) =>
    node.id === 'agent' ? { ...node, config: { ...node.config, ...agent } } : node,
  );
  return { ...graph, nodes } as Graph;
}

function titles(): string[] {
  return [...document.querySelectorAll('.simple-form__title, .el-collapse-item__header')].map(
    (item) => item.textContent?.trim() ?? '',
  );
}

function rowCheckbox(name: string): HTMLInputElement | null | undefined {
  return [...document.querySelectorAll<HTMLElement>('.binding-row')]
    .find((row) => row.querySelector('.binding-row__name')?.textContent === name)
    ?.querySelector<HTMLInputElement>('.el-checkbox__original');
}

function modelUnusable(): boolean {
  return document.querySelector('.model-field__target')?.classList.contains('is-unusable') ?? false;
}

describe('ToolsSection', () => {
  beforeAll(() => {
    stubLayout();
  });

  beforeEach(() => {
    listUsableModels.mockResolvedValue([plainModel(), toolModel()]);
    listUsableRoutes.mockResolvedValue([]);
    listToolBindings.mockResolvedValue([ORDERS, PAY]);
  });

  afterEach(() => {
    unmountAll();
    vi.clearAllMocks();
  });

  it('writes the checked bindings back to the agent node', async () => {
    const onApply = vi.fn();
    const config = { ...agentSpec.defaultConfig({ kind: 'chat' }), tool_binding_ids: ['b1'] };
    const inner = page(ToolsSection, agentTools());
    mount(PageHost, { inner, form: true, nodeId: 'agent', config, onApply });
    await vi.waitFor(() => {
      expect(rowCheckbox('支付')).toBeTruthy();
    });
    rowCheckbox('支付')?.click();
    expect(lastCall(onApply)).toEqual({
      type: 'node.config',
      nodeId: 'agent',
      path: ['tool_binding_ids'],
      value: ['b1', 'b2'],
    });
  });

  it('simple form shows tools after knowledge only when the page provides them', async () => {
    mount(PageHost, {
      inner: page(SimpleForm, agentTools()),
      graph: graphWith('chat'),
      onApply: vi.fn(),
    });
    await flush();
    expect(titles()).toEqual([
      '模型',
      '提示词',
      '知识库',
      '工具',
      '技能',
      '智能体工具',
      '输入字段',
      '对话',
      '高级',
    ]);
    unmountAll();
    mount(PageHost, { inner: page(SimpleForm, null), graph: graphWith('chat'), onApply: vi.fn() });
    await flush();
    expect(titles()).not.toContain('工具');
    expect(titles()).not.toContain('技能');
    expect(listToolBindings).toHaveBeenCalledTimes(1);
  });

  it('with tools bound the model has to call tools', async () => {
    const model = { model_or_route: 'm1', params: {} };
    const graph = graphWith('task', { model, tool_binding_ids: ['b1'] });
    const inner = page(SimpleForm, agentTools());
    const { props } = mount(PageHost, { inner, graph, onApply: vi.fn() });
    await vi.waitFor(() => {
      expect(modelUnusable()).toBe(true);
    });
    props.graph = graphWith('task', {
      model: { ...model, model_or_route: 'm2' },
      tool_binding_ids: ['b1'],
    });
    await flush();
    expect(modelUnusable()).toBe(false);
    props.graph = graphWith('task', { model, tool_binding_ids: [] });
    await flush();
    expect(modelUnusable()).toBe(false);
  });

  it('the agent node panel on the canvas has the same group', async () => {
    const START: AnyNode = { id: 'start', type: 'start', title: '', config: { inputs: [] } };
    const config = { ...agentSpec.defaultConfig({ kind: 'chat' }), tool_binding_ids: ['b2'] };
    const node: NodeOf<'agent'> = { id: 'agent_2', type: 'agent', title: '', config };
    const graph = chainGraph('chat', [START, node]);
    const panel = withTools(AgentPanel, agentTools());
    mountNode(panel, { graph, node, disabled: false, onApply: vi.fn() });
    await vi.waitFor(() => {
      expect(rowCheckbox('支付')?.checked).toBe(true);
    });
    const groups = [...document.querySelectorAll('.field-group__title')].map(
      (title) => title.textContent?.trim() ?? '',
    );
    expect(groups.indexOf('工具')).toBe(groups.indexOf('知识库') + 1);
  });
});
