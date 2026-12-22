import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { findByText, flush, unmountAll } from '@/testing';
import { newFieldDecl } from '@/workflow/controls/fieldDecl';
import {
  allDisabled,
  chainGraph,
  changeNumber,
  choose,
  fieldError,
  inputOf,
  lastCall,
  mountNode,
  openVariables,
  pickVariable,
  stubLayout,
  typeTemplate,
  usableModel,
  variableNames,
} from '@/workflow/controls/nodeTesting';
import type { AgentKind, AnyNode, Issue, NodeConfigOf, NodeOf } from '@/workflow/dsl/types';
import { llmSpec } from '.';
import LlmCard from './LlmCard.vue';
import LlmPanel from './LlmPanel.vue';

const listUsableModels = vi.fn();
const listUsableRoutes = vi.fn();

vi.mock('@/api/modelHub', async (original) => ({
  ...(await original<typeof import('@/api/modelHub')>()),
  listUsableModels: (...args: unknown[]) => listUsableModels(...args),
  listUsableRoutes: (...args: unknown[]) => listUsableRoutes(...args),
}));

type LlmConfig = NodeConfigOf<'llm'>;

const START: AnyNode = { id: 'start', type: 'start', title: '', config: { inputs: [] } };
const SEARCH: AnyNode = { id: 'kb_1', type: 'knowledge_retrieval', title: '查手册' };
/** 上游的智能体：citations 也是 array[object]，但不是检索结果，资料里不列 */
const HELPER: AnyNode = { id: 'agent_1', type: 'agent', title: '助手' };
const JSON_FORMAT: LlmConfig['response_format'] = {
  kind: 'json',
  fields: [newFieldDecl('city', 'string')],
};

function llmNode(config: Partial<LlmConfig> = {}): NodeOf<'llm'> {
  const base = llmSpec.defaultConfig({ kind: 'chat' });
  return { id: 'llm_1', type: 'llm', title: '', config: { ...base, ...config } };
}

function setupPanel(node: NodeOf<'llm'>, kind: AgentKind = 'chat', extra = {}) {
  const onApply = vi.fn();
  const graph = chainGraph(kind, [START, SEARCH, HELPER, node]);
  const mounted = mountNode(LlmPanel, { graph, node, disabled: false, onApply, ...extra });
  return { ...mounted, onApply };
}

function op(path: (string | number)[], value: unknown) {
  return { type: 'node.config', nodeId: 'llm_1', path, value };
}

function radio(label: string): HTMLElement | undefined {
  return findByText(label, '.el-radio');
}

describe('llm node', () => {
  beforeEach(() => {
    stubLayout();
    listUsableModels.mockResolvedValue([usableModel('gpt')]);
    listUsableRoutes.mockResolvedValue([]);
  });

  afterEach(() => {
    unmountAll();
    vi.clearAllMocks();
  });

  it('card shows the model name and a JSON tag for structured output', async () => {
    const model = { model_or_route: 'gpt', params: {} };
    const { root } = mountNode(LlmCard, {
      node: llmNode({ model, response_format: JSON_FORMAT }),
      kind: 'chat',
    });
    await vi.waitFor(() => {
      expect(root.querySelector('.model-summary')?.textContent).toBe('名gpt');
    });
    expect(root.querySelector('.summary-tags__tag')?.textContent?.trim()).toBe('JSON');
  });

  it('card without a model or JSON output is empty', async () => {
    const { root } = mountNode(LlmCard, { node: llmNode(), kind: 'task' });
    await flush();
    expect(root.textContent?.trim()).toBe('');
  });

  it('panel edits the model and the prompts at their DSL paths', async () => {
    const { onApply } = setupPanel(llmNode());
    await flush();
    await choose('模型', '名gpt · m-gpt');
    expect(lastCall(onApply)).toEqual(op(['model', 'model_or_route'], 'gpt'));
    typeTemplate('llm_1', '/config/system_prompt', '你是助手');
    expect(lastCall(onApply)).toEqual(op(['system_prompt'], '你是助手'));
    typeTemplate('llm_1', '/config/prompt', '总结一下');
    expect(lastCall(onApply)).toEqual(op(['prompt'], '总结一下'));
  });

  it('panel picks the context from an upstream retrieval', async () => {
    const { onApply } = setupPanel(llmNode());
    await flush();
    expect(variableNames(await openVariables('llm_1', '/config/context'))).toEqual(['result']);
    await pickVariable('llm_1', '/config/context', 'result');
    expect(lastCall(onApply)).toEqual(op(['context'], { ref: ['kb_1', 'result'] }));
  });

  it('history turns only show for chat agents', async () => {
    const { onApply } = setupPanel(llmNode());
    await flush();
    changeNumber('带上最近几轮', '3');
    expect(lastCall(onApply)).toEqual(op(['history_turns'], 3));
    unmountAll();
    setupPanel(llmNode(), 'task');
    await flush();
    expect(inputOf('带上最近几轮')).toBeNull();
  });

  it('panel switches the output format and keeps the declared fields', async () => {
    const { props, onApply } = setupPanel(llmNode({ response_format: JSON_FORMAT }));
    await flush();
    findByText('添加', 'button')?.click();
    expect(lastCall(onApply)).toEqual(
      op(
        ['response_format', 'fields'],
        [newFieldDecl('city', 'string'), newFieldDecl('field_1', 'string')],
      ),
    );
    radio('文本')?.click();
    expect(lastCall(onApply)).toEqual(op(['response_format'], { kind: 'text' }));
    props.node = llmNode({ response_format: { kind: 'text' } });
    await flush();
    expect(findByText('添加', 'button')).toBeUndefined();
    radio('JSON')?.click();
    expect(lastCall(onApply)).toEqual(op(['response_format'], JSON_FORMAT));
  });

  it('panel sets the max output tokens', async () => {
    const { onApply } = setupPanel(llmNode());
    await flush();
    changeNumber('最大输出 token', '500');
    expect(lastCall(onApply)).toEqual(op(['max_output_tokens'], 500));
  });

  it('read-only panel cannot be edited and emits nothing', async () => {
    const { root, onApply } = setupPanel(llmNode({ response_format: JSON_FORMAT }), 'chat', {
      disabled: true,
    });
    await flush();
    expect(allDisabled(root)).toBe(true);
    radio('文本')?.click();
    findByText('添加', 'button', root)?.click();
    expect(onApply).not.toHaveBeenCalled();
  });

  it('shows issues under their fields', async () => {
    const issue = (path: string): Issue => ({
      code: 'FIELD_REQUIRED',
      level: 'error',
      message: 'x',
      node_id: 'llm_1',
      path,
    });
    const issues = ['/config/prompt', '/config/response_format/fields', '/config/context'];
    setupPanel(llmNode({ response_format: { kind: 'json', fields: [] } }), 'chat', {
      issues: issues.map(issue),
    });
    await vi.waitFor(() => {
      expect(issues.map((path) => fieldError('llm_1', path))).toEqual([
        '必填项未填写',
        '必填项未填写',
        '必填项未填写',
      ]);
    });
  });
});
