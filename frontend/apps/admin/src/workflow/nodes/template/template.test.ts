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
import TemplateCard from './TemplateCard.vue';
import TemplatePanel from './TemplatePanel.vue';

const listUsableModels = vi.fn();
const listUsableRoutes = vi.fn();

vi.mock('@/api/modelHub', async (original) => ({
  ...(await original<typeof import('@/api/modelHub')>()),
  listUsableModels: (...args: unknown[]) => listUsableModels(...args),
  listUsableRoutes: (...args: unknown[]) => listUsableRoutes(...args),
}));

const START: AnyNode = { id: 'start', type: 'start', title: '', config: { inputs: [] } };

function templateNode(template: string): NodeOf<'template'> {
  return { id: 'tpl_1', type: 'template', title: '', config: { template } };
}

function setupPanel(node: NodeOf<'template'>, extra: Record<string, unknown> = {}) {
  const onApply = vi.fn();
  const graph = chainGraph('task', [START, node]);
  const mounted = mountNode(TemplatePanel, { graph, node, disabled: false, onApply, ...extra });
  return { ...mounted, onApply };
}

describe('template node', () => {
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
    const node = templateNode('城市：{{#start.city#}}\n日期：{{#sys.date#}}');
    const cardGraph = chainGraph('task', [START, node]);
    const { root } = mountNode(TemplateCard, { node, kind: 'task', cardGraph });
    await flush();
    expect(root.textContent?.trim()).toBe('城市：开始 / city');
  });

  it('panel edits the template', async () => {
    const { onApply } = setupPanel(templateNode('{{#start.city#}}'));
    await flush();
    typeTemplate('tpl_1', '/config/template', '城市：');
    expect(lastCall(onApply)).toEqual({
      type: 'node.config',
      nodeId: 'tpl_1',
      path: ['template'],
      value: '城市：{{#start.city#}}',
    });
  });

  it('read-only panel cannot be edited and emits nothing', async () => {
    const { root, onApply } = setupPanel(templateNode('x'), { disabled: true });
    await flush();
    expect(allDisabled(root)).toBe(true);
    expect(onApply).not.toHaveBeenCalled();
  });

  it('shows issues under the template', async () => {
    const issues: Issue[] = [
      {
        code: 'FIELD_REQUIRED',
        level: 'error',
        message: 'x',
        node_id: 'tpl_1',
        path: '/config/template',
      },
    ];
    setupPanel(templateNode(''), { issues });
    await vi.waitFor(() => {
      expect(fieldError('tpl_1', '/config/template')).toBe('必填项未填写');
    });
  });
});
