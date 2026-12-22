import { afterEach, describe, expect, it, vi } from 'vitest';
import { findByText, flush, mount, typeInto, unmountAll } from '@/testing';
import { SAMPLE_LIMIT_BOUNDS, sampleGraph } from '@/testing/draftEditor';
import type { ConversationVariable, Graph, Issue } from '../dsl/types';
import GraphSettings from './GraphSettings.vue';

const VARIABLES_MAX = 20;

interface SetupOptions {
  graph?: Graph;
  readonly?: boolean;
  issues?: Issue[];
  withBounds?: boolean;
}

function setup(options: SetupOptions = {}) {
  const apply = vi.fn();
  const close = vi.fn();
  const mounted = mount(GraphSettings, {
    graph: options.graph ?? sampleGraph('chat'),
    readonly: options.readonly ?? false,
    issues: options.issues ?? [],
    limitBounds: options.withBounds === false ? null : SAMPLE_LIMIT_BOUNDS,
    onApply: apply,
    onClose: close,
  });
  return { ...mounted, apply, close };
}

function chatWith(variables: ConversationVariable[]): Graph {
  return { ...sampleGraph('chat'), conversation_variables: variables };
}

function nameInputs(root: HTMLElement): HTMLInputElement[] {
  return [...root.querySelectorAll<HTMLInputElement>('input[aria-label="名字"]')];
}

describe('GraphSettings', () => {
  afterEach(() => {
    unmountAll();
  });

  it('has conversation variables and run limits for a chat flow', () => {
    const { root, apply } = setup();
    expect(root.textContent).toContain('会话变量');
    expect(root.textContent).toContain('运行上限');
    expect(root.textContent).toContain('暂无会话变量');
    findByText('添加', 'button', root)?.click();
    expect(apply).toHaveBeenLastCalledWith({
      type: 'graph.conversationVariables',
      value: [{ name: 'var_1', type: 'string' }],
    });
  });

  it('renames and removes a variable, masking the name', async () => {
    const { root, apply } = setup({ graph: chatWith([{ name: 'topic', type: 'string' }]) });
    await flush();
    const [name] = nameInputs(root);
    if (name) {
      typeInto(name, 'Topic-2');
    }
    expect(apply).toHaveBeenLastCalledWith({
      type: 'graph.conversationVariables',
      value: [{ name: 'topic2', type: 'string' }],
    });
    root.querySelector<HTMLElement>('.conversation-variables__remove')?.click();
    expect(apply).toHaveBeenLastCalledWith({ type: 'graph.conversationVariables', value: [] });
  });

  it('stops adding at 20 variables', () => {
    const variables = Array.from({ length: VARIABLES_MAX }, (_, index) => ({
      name: `v_${index}`,
      type: 'string' as const,
    }));
    const { root } = setup({ graph: chatWith(variables) });
    expect(findByText('添加', 'button', root)?.hasAttribute('disabled')).toBe(true);
  });

  it('has only run limits for a task flow, and works without bounds', () => {
    const { root } = setup({ graph: sampleGraph('task'), withBounds: false });
    expect(root.textContent).not.toContain('会话变量');
    expect(root.querySelectorAll('input').length).toBeGreaterThan(0);
  });

  it('is read-only on request', () => {
    const { root } = setup({
      graph: chatWith([{ name: 'topic', type: 'string' }]),
      readonly: true,
    });
    expect(nameInputs(root)[0]?.disabled).toBe(true);
    expect(findByText('添加', 'button', root)?.hasAttribute('disabled')).toBe(true);
  });

  it('shows issues at their fields, the rest of the flow-level ones on top, none of the nodes', async () => {
    const issues: Issue[] = [
      {
        code: 'NAME_DUPLICATE',
        level: 'error',
        message: '重名',
        node_id: null,
        path: '/conversation_variables/0/name',
      },
      { code: 'FIELD_INVALID', level: 'error', message: '不对', path: '/conversation_variables' },
      { code: 'FIELD_REQUIRED', level: 'error', message: '节点的', node_id: 'agent', path: '/x' },
    ];
    const { root } = setup({ graph: chatWith([{ name: 'topic', type: 'string' }]), issues });
    // 字段挂载后才认领自己的问题
    await flush();
    const name = '.issue-form-item[data-issue-path="/conversation_variables/0/name"]';
    expect(root.querySelector(name)?.classList.contains('is-error')).toBe(true);
    expect(root.querySelectorAll('.unmatched-issues__item')).toHaveLength(1);
  });

  it('closes from its header', () => {
    const { root, close } = setup();
    root.querySelector<HTMLElement>('.graph-settings__header button')?.click();
    expect(close).toHaveBeenCalledTimes(1);
  });
});
