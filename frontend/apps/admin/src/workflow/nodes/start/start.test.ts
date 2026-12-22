import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { findByText, flush, typeInto, unmountAll } from '@/testing';
import { newFieldDecl } from '@/workflow/controls/fieldDecl';
import {
  allDisabled,
  chainGraph,
  fieldError,
  fieldOf,
  lastCall,
  mountNode,
} from '@/workflow/controls/nodeTesting';
import type { AgentKind, FieldDecl, Issue, NodeOf } from '@/workflow/dsl/types';
import StartCard from './StartCard.vue';
import StartPanel from './StartPanel.vue';

const listUsableModels = vi.fn();
const listUsableRoutes = vi.fn();

vi.mock('@/api/modelHub', async (original) => ({
  ...(await original<typeof import('@/api/modelHub')>()),
  listUsableModels: (...args: unknown[]) => listUsableModels(...args),
  listUsableRoutes: (...args: unknown[]) => listUsableRoutes(...args),
}));

function field(name: string, extra: Partial<FieldDecl> = {}): FieldDecl {
  return { ...newFieldDecl(name, 'string'), ...extra };
}

function startNode(inputs: FieldDecl[]): NodeOf<'start'> {
  return { id: 'start', type: 'start', title: '', config: { inputs } };
}

function tags(root: HTMLElement): string[] {
  return [...root.querySelectorAll('.summary-tags__tag')].map(
    (tag) => tag.textContent?.trim() ?? '',
  );
}

function issue(path: string, extra: Partial<Issue> = {}): Issue {
  return { code: 'FIELD_REQUIRED', level: 'error', message: 'x', node_id: 'start', path, ...extra };
}

function setupPanel(node: NodeOf<'start'>, extra: Record<string, unknown> = {}) {
  const onApply = vi.fn();
  const graph = chainGraph('task', [node]);
  const mounted = mountNode(StartPanel, { graph, node, disabled: false, onApply, ...extra });
  return { ...mounted, onApply };
}

describe('start node', () => {
  beforeEach(() => {
    listUsableModels.mockResolvedValue([]);
    listUsableRoutes.mockResolvedValue([]);
  });

  afterEach(() => {
    unmountAll();
    vi.clearAllMocks();
  });

  it.each<[AgentKind, string[]]>([
    ['chat', ['用户问题', '订单号', 'amount']],
    ['task', ['订单号', 'amount']],
  ])('card of a %s agent lists the input names', async (kind, expected) => {
    const node = startNode([field('order_no', { label: '订单号' }), field('amount'), field('')]);
    const { root } = mountNode(StartCard, { node, kind });
    await flush();
    expect(tags(root)).toEqual(expected);
  });

  it('card of a task agent without inputs is empty', async () => {
    const { root } = mountNode(StartCard, { node: startNode([]), kind: 'task' });
    await flush();
    expect(root.querySelector('.summary-tags')).toBeNull();
  });

  it('panel edits the inputs at their DSL paths', async () => {
    const { root, onApply } = setupPanel(startNode([field('input_1')]));
    await flush();
    findByText('添加', 'button', root)?.click();
    expect(lastCall(onApply)).toEqual({
      type: 'node.config',
      nodeId: 'start',
      path: ['inputs'],
      value: [field('input_1'), newFieldDecl('input_2', 'string')],
    });
    const name = root.querySelector<HTMLInputElement>('input[aria-label="名字"]');
    typeInto(name!, 'Order No');
    expect(lastCall(onApply)).toEqual({
      type: 'node.config',
      nodeId: 'start',
      path: ['inputs', 0, 'name'],
      value: 'orderno',
    });
  });

  it('panel rejects the reserved names in place', async () => {
    setupPanel(startNode([field('query')]));
    // ElFormItem 的错误文字晚 100ms 才出来
    await vi.waitFor(() => {
      expect(fieldError('start', '/config/inputs/0/name')).toBe('保留名');
    });
  });

  it('read-only panel cannot be edited and emits nothing', async () => {
    const { root, onApply } = setupPanel(startNode([field('input_1')]), { disabled: true });
    await flush();
    expect(allDisabled(root)).toBe(true);
    findByText('添加', 'button', root)?.click();
    expect(onApply).not.toHaveBeenCalled();
  });

  it('shows issues under their fields', async () => {
    const issues = [
      issue('/config/inputs/0/label', { code: 'FIELD_INVALID' }),
      issue('/config/inputs', { code: 'FIELD_INVALID', level: 'warning' }),
    ];
    setupPanel(startNode([field('input_1')]), { issues });
    await vi.waitFor(() => {
      expect(fieldError('start', '/config/inputs/0/label')).toBe('填写的值不合法');
    });
    expect(fieldOf('start', '/config/inputs')?.classList.contains('is-warning')).toBe(true);
  });
});
