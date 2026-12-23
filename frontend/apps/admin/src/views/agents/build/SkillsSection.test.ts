import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import { type Component, defineComponent, h, ref } from 'vue';
import type { ToolBindingOut } from '@/api/toolBindings';
import { flush, unmountAll } from '@/testing';
import { sampleGraph } from '@/testing/draftEditor';
import {
  agentTools,
  binding,
  bindingOperation,
  withTools,
} from '@/views/agents/bindings/bindingsTesting';
import {
  allDisabled,
  fieldError,
  lastCall,
  mountNode,
  stubLayout,
  usableModel,
} from '@/workflow/controls/nodeTesting';
import { findNode } from '@/workflow/dsl/graph';
import type { Graph, Issue, NodeConfigOf, NodeOf } from '@/workflow/dsl/types';
import { createDraftChanges, type DraftChanges } from '@/workflow/editor/draftChanges';
import { createDraftState, type DraftState } from '@/workflow/editor/draftState';
import AgentPanel from '@/workflow/nodes/agent/AgentPanel.vue';
import SimpleForm from './SimpleForm.vue';

// 「技能」一组（store-v1.md 10.3、12.3），简单表单和画布上智能体节点的面板共用

const listToolBindings = vi.fn();
const listUsableModels = vi.fn();
const listUsableRoutes = vi.fn();

vi.mock('@/api/toolBindings', async (original) => ({
  ...(await original<typeof import('@/api/toolBindings')>()),
  listToolBindings: (...args: unknown[]) => listToolBindings(...args),
  listHttpCredentials: vi.fn().mockResolvedValue([]),
}));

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

type AgentConfig = NodeConfigOf<'agent'>;

const OLD_HARNESS = 'agent-loop/1';
const NEW_HARNESS = 'agent-loop/2';
const SKILL_LIMIT = 5;

function named(id: string, name: string, type: ToolBindingOut['tool']['type']): ToolBindingOut {
  return binding(id, { tool: { ...binding(id).tool, name, type } });
}

const ORDERS = named('b1', '订单', 'mcp');
const PUBLISH = binding('sk1', {
  tool: { ...binding('sk1').tool, name: '作品发布', type: 'skill' },
  operations: [bindingOperation('publish', { function_name: 'run_skill_script' })],
});
const REPORT = named('sk2', '周报', 'skill');

function graphWith(config: Partial<AgentConfig>): Graph {
  const graph = sampleGraph('chat');
  const nodes = graph.nodes?.map((node) =>
    node.type === 'agent' ? { ...node, config: { ...node.config, ...config } } : node,
  );
  return { ...graph, nodes } as Graph;
}

interface Draft {
  state: DraftState;
  changes: DraftChanges;
}

/** 编辑器里管图和历史的那部分，用真的：一步改完、一次撤销要在这里看 */
function draftWith(config: Partial<AgentConfig>): Draft {
  const state = createDraftState('agt_1');
  state.graph.value = graphWith(config);
  const changes = createDraftChanges(state, { readonly: ref(false), onChange: () => undefined });
  return { state, changes };
}

function agentOf(graph: Graph | null): NodeOf<'agent'> {
  return findNode(graph, 'agent') as NodeOf<'agent'>;
}

/** 草稿里和技能有关的两个字段 */
function skillsOf({ state }: Draft): unknown[] {
  const config = agentOf(state.graph.value).config;
  return [config?.harness, config?.skill_binding_ids];
}

/** 面板的修改交给草稿，草稿变了再给面板，同画布 */
function panelOf({ state, changes }: Draft): Component {
  return defineComponent({
    name: 'DraftPanel',
    setup: () => () => {
      const graph = state.graph.value as Graph;
      return h(AgentPanel, {
        graph,
        node: agentOf(graph),
        disabled: false,
        onApply: changes.apply,
      });
    },
  });
}

async function openDraft(config: Partial<AgentConfig>): Promise<Draft> {
  const draft = draftWith(config);
  mountNode(withTools(panelOf(draft), agentTools()), {});
  await vi.waitFor(() => expect(rowsIn('技能').length).toBeGreaterThan(0));
  return draft;
}

function setupPanel(config: Partial<AgentConfig>, extra: Record<string, unknown> = {}) {
  const onApply = vi.fn();
  const graph = graphWith(config);
  const props = { graph, node: agentOf(graph), disabled: false, onApply, ...extra };
  return { ...mountNode(withTools(AgentPanel, agentTools()), props), onApply };
}

function groupOf(title: string): HTMLElement | undefined {
  return [...document.querySelectorAll<HTMLElement>('.field-group')].find(
    (group) => group.querySelector('.field-group__title')?.textContent?.trim() === title,
  );
}

function rowsIn(title: string): HTMLElement[] {
  return [...(groupOf(title)?.querySelectorAll<HTMLElement>('.binding-row') ?? [])];
}

function namesIn(title: string): string[] {
  return rowsIn(title).map(
    (row) => row.querySelector('.binding-row__name')?.textContent?.trim() ?? '',
  );
}

function checkbox(title: string, name: string): HTMLInputElement | null | undefined {
  return rowsIn(title)
    .find((row) => row.querySelector('.binding-row__name')?.textContent === name)
    ?.querySelector<HTMLInputElement>('.el-checkbox__original');
}

describe('SkillsSection', () => {
  beforeAll(() => {
    stubLayout();
  });

  beforeEach(() => {
    listToolBindings.mockResolvedValue([ORDERS, PUBLISH, REPORT]);
    listUsableModels.mockResolvedValue([
      usableModel('m1'),
      { ...usableModel('m2'), capabilities: ['text', 'tool_call'] },
    ]);
    listUsableRoutes.mockResolvedValue([]);
  });

  afterEach(() => {
    unmountAll();
    vi.clearAllMocks();
  });

  it('lists tools and skills in their own groups', async () => {
    await openDraft({});
    expect(namesIn('工具')).toEqual(['订单']);
    expect(namesIn('技能')).toEqual(['作品发布', '周报']);
    expect(groupOf('技能')?.textContent).toContain('1 个脚本');
    expect(groupOf('技能')?.textContent).toContain('添加技能');
    // 两组共用一份列表，只拉一次
    expect(listToolBindings).toHaveBeenCalledTimes(1);
  });

  it('picks the first skill and switches the harness in one step, undone at once', async () => {
    const draft = await openDraft({ harness: OLD_HARNESS });
    const before = draft.state.graph.value;
    checkbox('技能', '作品发布')?.click();
    await flush();
    expect(skillsOf(draft)).toEqual([NEW_HARNESS, ['sk1']]);
    expect([...draft.state.staleFields.value].sort()).toEqual([
      'agent:/config/harness',
      'agent:/config/skill_binding_ids',
    ]);

    draft.changes.undo();
    await flush();
    expect(draft.state.graph.value).toBe(before);
    expect(draft.changes.canUndo.value).toBe(false);
    expect(checkbox('技能', '作品发布')?.checked).toBe(false);

    draft.changes.redo();
    expect(skillsOf(draft)).toEqual([NEW_HARNESS, ['sk1']]);
  });

  it('keeps the harness when the last skill is removed', async () => {
    const draft = await openDraft({ harness: OLD_HARNESS });
    checkbox('技能', '作品发布')?.click();
    await flush();
    checkbox('技能', '作品发布')?.click();
    await flush();
    expect(skillsOf(draft)).toEqual([NEW_HARNESS, []]);
  });

  it('stops at five skills', async () => {
    const more = Array.from({ length: SKILL_LIMIT + 1 }, (_, index) =>
      named(`sk${index}`, `技能${index}`, 'skill'),
    );
    listToolBindings.mockResolvedValue(more);
    const picked = more.slice(0, SKILL_LIMIT).map((item) => item.id);
    setupPanel({ skill_binding_ids: picked });
    await vi.waitFor(() => expect(namesIn('技能')).toHaveLength(more.length));
    expect(checkbox('技能', `技能${SKILL_LIMIT}`)?.disabled).toBe(true);
    expect(checkbox('技能', '技能0')?.disabled).toBe(false);
  });

  it('a pick of the wrong kind keeps its row and issue, and can only be unchecked', async () => {
    const issues: Issue[] = [
      {
        code: 'FIELD_INVALID',
        level: 'error',
        message: 'x',
        node_id: 'agent',
        path: '/config/tool_binding_ids/0',
      },
      {
        code: 'SKILL_BINDING_INVALID',
        level: 'error',
        message: 'x',
        node_id: 'agent',
        path: '/config/skill_binding_ids/0',
      },
    ];
    const config = { tool_binding_ids: ['sk1'], skill_binding_ids: ['b1'] };
    const { onApply } = setupPanel(config, { issues });
    await vi.waitFor(() => expect(namesIn('工具')).toEqual(['订单', '作品发布']));
    expect(namesIn('技能')).toEqual(['订单', '作品发布', '周报']);
    // 表单项的错误文字比行晚一点出来（Element Plus 有防抖）
    await vi.waitFor(() => {
      expect(fieldError('agent', '/config/tool_binding_ids/0')).toBe('填写的值不合法');
      expect(fieldError('agent', '/config/skill_binding_ids/0')).toBe('选的绑定不是技能');
    });
    // 编辑、删除在它自己那一组
    const misplaced = rowsIn('技能')[0];
    expect(misplaced?.querySelector('.binding-row__actions')).toBeNull();
    checkbox('技能', '订单')?.click();
    expect(lastCall(onApply)).toMatchObject({ path: ['skill_binding_ids'], value: [] });
    checkbox('工具', '作品发布')?.click();
    expect(lastCall(onApply)).toMatchObject({ path: ['tool_binding_ids'], value: [] });
  });

  it('with a skill picked the model has to call tools', async () => {
    const model = { model_or_route: 'm1', params: {} };
    const unusable = () =>
      document.querySelector('.model-field__target')?.classList.contains('is-unusable');
    const { props } = setupPanel({ model, skill_binding_ids: ['sk1'] });
    await vi.waitFor(() => expect(unusable()).toBe(true));
    props.node = agentOf(graphWith({ model, skill_binding_ids: [] }));
    await flush();
    expect(unusable()).toBe(false);
  });

  it('read-only panel lists the skills but cannot be edited', async () => {
    const { root, onApply } = setupPanel({ skill_binding_ids: ['sk1'] }, { disabled: true });
    await vi.waitFor(() => expect(checkbox('技能', '作品发布')?.checked).toBe(true));
    expect(allDisabled(root)).toBe(true);
    checkbox('技能', '周报')?.click();
    expect(onApply).not.toHaveBeenCalled();
  });

  it('simple form edits the same field of the agent node', async () => {
    const onApply = vi.fn();
    const graph = graphWith({ harness: OLD_HARNESS });
    mountNode(withTools(SimpleForm, agentTools()), { graph, onApply });
    const box = await vi.waitFor(() => {
      const row = [...document.querySelectorAll('.binding-row')].find((item) =>
        item.textContent?.includes('作品发布'),
      );
      return row!.querySelector<HTMLInputElement>('.el-checkbox__original')!;
    });
    box.click();
    expect(lastCall(onApply)).toEqual({
      type: 'node.config',
      nodeId: 'agent',
      path: ['skill_binding_ids'],
      value: ['sk1'],
      also: [{ path: ['harness'], value: NEW_HARNESS }],
    });
  });

  it('says so when there are no skills yet', async () => {
    listToolBindings.mockResolvedValue([ORDERS]);
    setupPanel({});
    await vi.waitFor(() => expect(groupOf('技能')?.textContent).toContain('暂无技能'));
    expect(groupOf('工具')?.textContent).not.toContain('暂无工具');
  });
});
