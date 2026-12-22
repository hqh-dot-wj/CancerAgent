import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { flush, unmountAll } from '@/testing';
import {
  allDisabled,
  chainGraph,
  fieldError,
  lastCall,
  mountNode,
  stubLayout,
  typeTemplate,
} from '@/workflow/controls/nodeTesting';
import type { AnyNode, Issue, NodeOf } from '@/workflow/dsl/types';
import AnswerCard from './AnswerCard.vue';
import AnswerPanel from './AnswerPanel.vue';

const listUsableModels = vi.fn();
const listUsableRoutes = vi.fn();

vi.mock('@/api/modelHub', async (original) => ({
  ...(await original<typeof import('@/api/modelHub')>()),
  listUsableModels: (...args: unknown[]) => listUsableModels(...args),
  listUsableRoutes: (...args: unknown[]) => listUsableRoutes(...args),
}));

const START: AnyNode = { id: 'start', type: 'start', title: '', config: { inputs: [] } };
const LOOKUP: AnyNode = { id: 'llm_1', type: 'llm', title: '查订单' };

function answerNode(text: string): NodeOf<'answer'> {
  return { id: 'answer_1', type: 'answer', title: '', config: { text } };
}

function setupPanel(node: NodeOf<'answer'>, extra: Record<string, unknown> = {}) {
  const onApply = vi.fn();
  const graph = chainGraph('chat', [START, node]);
  const mounted = mountNode(AnswerPanel, { graph, node, disabled: false, onApply, ...extra });
  return { ...mounted, onApply };
}

describe('answer node', () => {
  beforeEach(() => {
    stubLayout();
    listUsableModels.mockResolvedValue([]);
    listUsableRoutes.mockResolvedValue([]);
  });

  afterEach(() => {
    unmountAll();
    vi.clearAllMocks();
  });

  it('card shows the first line with placeholders as chips', async () => {
    const node = answerNode('\n订单 {{#llm_1.text#}} 已发货\n第二行');
    const cardGraph = chainGraph('chat', [START, LOOKUP, node]);
    const { root } = mountNode(AnswerCard, { node, kind: 'chat', cardGraph });
    await flush();
    expect(root.textContent?.trim()).toBe('订单 查订单 / text 已发货');
    const chip = root.querySelector('.template-preview__chip');
    expect(chip?.textContent).toBe('查订单 / text');
    expect(chip?.getAttribute('title')).toBe('{{#llm_1.text#}}');
  });

  it('card of an empty reply is empty', async () => {
    const { root } = mountNode(AnswerCard, { node: answerNode(''), kind: 'chat' });
    await flush();
    expect(root.querySelector('.template-preview')).toBeNull();
  });

  it('panel edits the reply text', async () => {
    const { onApply } = setupPanel(answerNode('好的'));
    await flush();
    typeTemplate('answer_1', '/config/text', '你好，');
    expect(lastCall(onApply)).toEqual({
      type: 'node.config',
      nodeId: 'answer_1',
      path: ['text'],
      value: '你好，好的',
    });
  });

  it('read-only panel cannot be edited and emits nothing', async () => {
    const { root, onApply } = setupPanel(answerNode('好的'), { disabled: true });
    await flush();
    expect(allDisabled(root)).toBe(true);
    expect(onApply).not.toHaveBeenCalled();
  });

  it('shows issues under the reply text', async () => {
    const issues: Issue[] = [
      {
        code: 'FIELD_REQUIRED',
        level: 'error',
        message: 'x',
        node_id: 'answer_1',
        path: '/config/text',
      },
    ];
    setupPanel(answerNode(''), { issues });
    await vi.waitFor(() => {
      expect(fieldError('answer_1', '/config/text')).toBe('必填项未填写');
    });
  });
});
