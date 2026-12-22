import { afterEach, describe, expect, it, vi } from 'vitest';
import { flush, mount, typeInto, unmountAll } from '@/testing';
import type { ScopeVariable } from '../dsl/scope';
import type { Graph } from '../dsl/types';
import VariablePicker from './VariablePicker.vue';

const scope = vi.hoisted(() => ({ variables: [] as ScopeVariable[] }));

vi.mock('@/workflow/dsl/scope', () => ({ availableVariables: () => scope.variables }));

function variable(
  namespace: string,
  name: string,
  type: ScopeVariable['type'],
  source: ScopeVariable['source'] = 'node',
): ScopeVariable {
  return { namespace, name, type, trusted: source === 'sys', source };
}

/** start → summary → writer（当前节点）；llm_a 在 summary 之后才接上 */
const GRAPH = {
  kind: 'chat',
  nodes: [
    { id: 'start', type: 'start', title: '' },
    { id: 'llm_a', type: 'llm', title: '润色' },
    { id: 'summary', type: 'llm', title: '' },
    { id: 'writer', type: 'agent', title: '' },
  ],
  edges: [
    { source: 'start', source_handle: 'out', target: 'summary' },
    { source: 'summary', source_handle: 'out', target: 'llm_a' },
    { source: 'llm_a', source_handle: 'out', target: 'writer' },
  ],
} as unknown as Graph;

const ALL = [
  variable('sys', 'user_id', 'string', 'sys'),
  variable('start', 'query', 'string', 'start'),
  variable('start', 'files', 'array[file]', 'start'),
  variable('start', 'count', 'number', 'start'),
  variable('llm_a', 'text', 'string'),
  variable('summary', 'text', 'string'),
  variable('summary', 'doc', 'file'),
];

function setup(props: Record<string, unknown> = {}) {
  const onPick = vi.fn();
  const onClose = vi.fn();
  const mounted = mount(VariablePicker, {
    graph: GRAPH,
    nodeId: 'writer',
    onPick,
    onClose,
    ...props,
  });
  return { ...mounted, onPick, onClose };
}

function groups(root: HTMLElement): string[][] {
  return [...root.querySelectorAll('.variable-picker__group')].map((group) => [
    group.querySelector('.variable-picker__title')?.textContent?.trim() ?? '',
    ...[...group.querySelectorAll('.variable-picker__name')].map((item) => item.textContent ?? ''),
  ]);
}

function press(root: HTMLElement, key: string): void {
  root
    .querySelector('.variable-picker')
    ?.dispatchEvent(new KeyboardEvent('keydown', { key, bubbles: true }));
}

describe('VariablePicker', () => {
  afterEach(() => {
    unmountAll();
    scope.variables = [];
  });

  it('groups by source with upstream nodes in graph order, hiding start.files', () => {
    scope.variables = ALL;
    const { root } = setup();
    expect(groups(root)).toEqual([
      ['系统', 'user_id'],
      ['开始', 'query', 'count'],
      ['大模型', 'text', 'doc'],
      ['润色', 'text'],
    ]);
  });

  it('filters by exact type, by trust, and keeps all but files in templates', () => {
    scope.variables = ALL;
    const typed = setup({ types: ['number'] });
    expect(groups(typed.root)).toEqual([['开始', 'count']]);
    unmountAll();
    const trusted = setup({ template: true, trustedOnly: true });
    expect(groups(trusted.root)).toEqual([['系统', 'user_id']]);
    unmountAll();
    const template = setup({ template: true });
    expect(groups(template.root).flat()).not.toContain('doc');
  });

  it('searches by name or group title', async () => {
    scope.variables = ALL;
    const { root } = setup();
    const search = root.querySelector<HTMLInputElement>('input[aria-label="变量名"]');
    typeInto(search!, '润色');
    await flush();
    expect(groups(root)).toEqual([['润色', 'text']]);
    typeInto(search!, 'cou');
    await flush();
    expect(groups(root)).toEqual([['开始', 'count']]);
  });

  it('picks by click or keyboard, and closes on Escape', async () => {
    scope.variables = ALL;
    const { root, onPick, onClose } = setup();
    root.querySelectorAll<HTMLElement>('.variable-picker__item')[1]?.click();
    expect(onPick).toHaveBeenLastCalledWith(ALL[1]);
    press(root, 'ArrowDown');
    press(root, 'ArrowDown');
    await flush();
    expect(root.querySelector('.variable-picker__item.is-active')?.textContent).toContain('count');
    press(root, 'Enter');
    expect(onPick).toHaveBeenLastCalledWith(ALL[3]);
    press(root, 'ArrowUp');
    press(root, 'ArrowUp');
    press(root, 'ArrowUp');
    press(root, 'Enter');
    expect(onPick).toHaveBeenLastCalledWith(ALL[4]);
    press(root, 'Escape');
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it('says so when nothing can be referenced', () => {
    scope.variables = [variable('start', 'files', 'array[file]', 'start')];
    const { root } = setup();
    expect(root.textContent?.trim()).toBe('暂无可用变量');
    expect(root.querySelector('input')).toBeNull();
  });
});
