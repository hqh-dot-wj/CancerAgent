import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { KnowledgeBaseOut } from '@/api/knowledge';
import { flush, unmountAll } from '@/testing';
import { focusFieldIn } from '@/workflow/controls/fieldFocus';
import { resetKbNames } from '@/workflow/controls/kbNames';
import {
  allDisabled,
  chainGraph,
  changeNumber,
  choose,
  fieldError,
  inputOf,
  lastCall,
  mountNode,
  pickVariable,
  stubLayout,
  typeTemplate,
  usableModel,
} from '@/workflow/controls/nodeTesting';
import type { AgentKind, AnyNode, Issue, NodeConfigOf, NodeOf } from '@/workflow/dsl/types';
import { agentSpec } from '.';
import AgentCard from './AgentCard.vue';
import AgentPanel from './AgentPanel.vue';

const listUsableModels = vi.fn();
const listUsableRoutes = vi.fn();
const listKnowledgeBases = vi.fn();
const getKnowledgeBase = vi.fn();

vi.mock('@/api/modelHub', async (original) => ({
  ...(await original<typeof import('@/api/modelHub')>()),
  listUsableModels: (...args: unknown[]) => listUsableModels(...args),
  listUsableRoutes: (...args: unknown[]) => listUsableRoutes(...args),
}));

vi.mock('@/api/knowledge', async (original) => ({
  ...(await original<typeof import('@/api/knowledge')>()),
  listKnowledgeBases: (...args: unknown[]) => listKnowledgeBases(...args),
  getKnowledgeBase: (...args: unknown[]) => getKnowledgeBase(...args),
}));

type AgentConfig = NodeConfigOf<'agent'>;

/** 画布上新加的智能体节点：id 不是简单形状里的 agent */
const NODE_ID = 'agent_2';
const START: AnyNode = { id: 'start', type: 'start', title: '', config: { inputs: [] } };
const SEARCH: AnyNode = { id: 'kb_1', type: 'knowledge_retrieval', title: '查手册' };
const KNOWLEDGE: AgentConfig['knowledge'] = {
  kb_ids: ['kb-1', 'kb-2'],
  query: '',
  options: { rerank: true },
  no_hit_policy: { mode: 'fixed_reply', text: '' },
};

function kb(id: string, name: string): KnowledgeBaseOut {
  return { id, name, status: 'active', my_actions: ['view', 'use'] } as unknown as KnowledgeBaseOut;
}

function agentNode(config: Partial<AgentConfig> = {}): NodeOf<'agent'> {
  const base = agentSpec.defaultConfig({ kind: 'chat' });
  return { id: NODE_ID, type: 'agent', title: '', config: { ...base, ...config } };
}

function setupPanel(node: NodeOf<'agent'>, kind: AgentKind = 'chat', extra = {}) {
  const onApply = vi.fn();
  const graph = chainGraph(kind, [START, SEARCH, node]);
  const mounted = mountNode(AgentPanel, { graph, node, disabled: false, onApply, ...extra });
  return { ...mounted, onApply };
}

function op(path: string[], value: unknown) {
  return { type: 'node.config', nodeId: NODE_ID, path, value };
}

function tags(root: HTMLElement): string[] {
  return [...root.querySelectorAll('.summary-tags__tag')].map(
    (tag) => tag.textContent?.trim() ?? '',
  );
}

describe('agent node', () => {
  beforeEach(() => {
    stubLayout();
    listUsableModels.mockResolvedValue([usableModel('gpt')]);
    listUsableRoutes.mockResolvedValue([]);
    listKnowledgeBases.mockResolvedValue({ items: [kb('kb-1', '制度')], next_cursor: null });
    getKnowledgeBase.mockImplementation((id: string) => Promise.resolve(kb(id, id)));
  });

  afterEach(() => {
    unmountAll();
    resetKbNames();
    vi.clearAllMocks();
  });

  it('starts new nodes on the harness that can carry skills', () => {
    const context = { kind: 'chat' } as const;
    // 草稿里没写运行框架的照旧按 agent-loop/1 读
    expect(agentSpec.defaultConfig(context).harness).toBe('agent-loop/1');
    const config = agentSpec.newConfig?.(context);
    expect(config).toEqual({ ...agentSpec.defaultConfig(context), harness: 'agent-loop/2' });
    expect(config && agentSpec.outputs(config, context).map((item) => item.name)).toEqual([
      'text',
      'citations',
      'files',
    ]);
  });

  it('card shows the model and the counts of bases, tools and skills', async () => {
    const node = agentNode({
      model: { model_or_route: 'gpt', params: {} },
      knowledge: KNOWLEDGE,
      tool_binding_ids: ['tb-1'],
      skill_binding_ids: ['sk-1', 'sk-2'],
    });
    const { root } = mountNode(AgentCard, { node, kind: 'chat' });
    await vi.waitFor(() => {
      expect(root.querySelector('.model-summary')?.textContent).toBe('名gpt');
    });
    expect(tags(root)).toEqual(['知识库 2', '工具 1', '技能 2']);
  });

  it('card of a blank agent is empty', async () => {
    const { root } = mountNode(AgentCard, { node: agentNode(), kind: 'task' });
    await flush();
    expect(root.textContent?.trim()).toBe('');
  });

  it('panel edits the model and the prompts of its own node', async () => {
    const { onApply } = setupPanel(agentNode());
    await flush();
    await choose('模型', '名gpt · m-gpt');
    expect(lastCall(onApply)).toEqual(op(['model', 'model_or_route'], 'gpt'));
    typeTemplate(NODE_ID, '/config/system_prompt', '你是客服');
    expect(lastCall(onApply)).toEqual(op(['system_prompt'], '你是客服'));
    typeTemplate(NODE_ID, '/config/query', '问题：');
    expect(lastCall(onApply)).toEqual(op(['query'], '问题：'));
    await pickVariable(NODE_ID, '/config/context', 'result');
    expect(lastCall(onApply)).toEqual(op(['context'], { ref: ['kb_1', 'result'] }));
  });

  it('panel builds the knowledge block when a base is picked', async () => {
    const { onApply } = setupPanel(agentNode(), 'task');
    await flush();
    await choose('知识库', '制度');
    expect(lastCall(onApply)).toEqual(op(['knowledge'], { ...KNOWLEDGE, kb_ids: ['kb-1'] }));
    expect(inputOf('带上最近几轮')).toBeNull();
  });

  it('panel edits the history turns and the limits', async () => {
    const { onApply } = setupPanel(agentNode({ knowledge: KNOWLEDGE }));
    await flush();
    changeNumber('带上最近几轮', '4');
    expect(lastCall(onApply)).toEqual(op(['history_turns'], 4));
    typeTemplate(NODE_ID, '/config/knowledge/query', '退货');
    expect(lastCall(onApply)).toEqual(op(['knowledge', 'query'], '退货'));
    changeNumber('最大步数', '6');
    expect(lastCall(onApply)).toEqual(op(['limits', 'max_steps'], 6));
  });

  it('opens the advanced collapse to focus a limit', async () => {
    const { root } = setupPanel(agentNode());
    await flush();
    expect(focusFieldIn(root, NODE_ID, '/config/limits/max_steps')).toBe(true);
    await flush();
    const open = [...root.querySelectorAll('.el-collapse-item.is-active')];
    expect(open.map((item) => item.getAttribute('data-collapse'))).toEqual(['advanced']);
  });

  it('read-only panel cannot be edited and emits nothing', async () => {
    const { root, onApply } = setupPanel(agentNode({ knowledge: KNOWLEDGE }), 'chat', {
      disabled: true,
    });
    await flush();
    expect(allDisabled(root)).toBe(true);
    changeNumber('带上最近几轮', '4');
    expect(onApply).not.toHaveBeenCalled();
  });

  it('shows issues under their fields', async () => {
    const issue = (path: string): Issue => ({
      code: 'FIELD_REQUIRED',
      level: 'error',
      message: 'x',
      node_id: NODE_ID,
      path,
    });
    const paths = ['/config/query', '/config/context', '/config/knowledge/kb_ids'];
    setupPanel(agentNode({ knowledge: KNOWLEDGE }), 'chat', { issues: paths.map(issue) });
    await vi.waitFor(() => {
      expect(paths.map((path) => fieldError(NODE_ID, path))).toEqual([
        '必填项未填写',
        '必填项未填写',
        '必填项未填写',
      ]);
    });
  });
});
