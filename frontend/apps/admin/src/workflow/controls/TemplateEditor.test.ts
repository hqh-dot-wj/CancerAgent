import { EditorView, runScopeHandlers } from '@codemirror/view';
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest';
import { flush, mount, unmountAll } from '@/testing';
import { sampleGraph } from '@/testing/draftEditor';
import type { ScopeVariable } from '../dsl/scope';
import TemplateEditor from './TemplateEditor.vue';

const VARIABLES = vi.hoisted((): ScopeVariable[] => [
  { namespace: 'sys', name: 'user_id', type: 'string', trusted: true, source: 'sys' },
  { namespace: 'start', name: 'query', type: 'string', trusted: false, source: 'start' },
]);

vi.mock('@/workflow/dsl/scope', () => ({ availableVariables: () => VARIABLES }));

/** jsdom 没有排版：CodeMirror 量尺寸时要用到 Range 的这两个方法 */
function stubLayout(): void {
  const empty = { x: 0, y: 0, width: 0, height: 0, top: 0, right: 0, bottom: 0, left: 0 };
  const rect = (): DOMRect => ({ ...empty, toJSON: () => empty });
  const rects = (): DOMRectList =>
    Object.assign([], { item: () => null }) as unknown as DOMRectList;
  Range.prototype.getBoundingClientRect = rect;
  Range.prototype.getClientRects = rects;
}

function editorView(root: HTMLElement): EditorView {
  const dom = root.querySelector<HTMLElement>('.cm-editor');
  const view = dom ? EditorView.findFromDOM(dom) : null;
  if (!view) {
    throw new Error('没有找到编辑器');
  }
  return view;
}

function chips(root: HTMLElement): HTMLElement[] {
  return [...root.querySelectorAll<HTMLElement>('.template-chip')];
}

function setup(props: Record<string, unknown> = {}) {
  const onUpdate = vi.fn();
  const mounted = mount(TemplateEditor, {
    modelValue: '',
    graph: sampleGraph('chat'),
    nodeId: 'agent',
    'onUpdate:modelValue': onUpdate,
    ...props,
  });
  return { ...mounted, onUpdate, view: editorView(mounted.root) };
}

function type(view: EditorView, text: string): void {
  const at = view.state.selection.main.head;
  view.dispatch({
    changes: { from: at, insert: text },
    selection: { anchor: at + text.length },
    userEvent: 'input.type',
  });
}

function pickerOption(name: string): HTMLElement | undefined {
  return [...document.querySelectorAll<HTMLElement>('.variable-picker__item')].find(
    (item) => item.querySelector('.variable-picker__name')?.textContent === name,
  );
}

describe('TemplateEditor', () => {
  beforeAll(stubLayout);

  afterEach(() => {
    unmountAll();
  });

  it('shows the value with placeholders as chips; unknown references are red and show the raw text', async () => {
    const { root, view } = setup({ modelValue: '你好 {{#sys.user_id#}}，{{#llm.text#}}' });
    await flush();
    expect(view.state.doc.toString()).toBe('你好 {{#sys.user_id#}}，{{#llm.text#}}');
    const [known, unknown] = chips(root);
    expect(known?.textContent).toBe('系统 / user_id');
    expect(known?.classList.contains('is-invalid')).toBe(false);
    expect(unknown?.classList.contains('is-invalid')).toBe(true);
    expect(unknown?.title).toBe('{{#llm.text#}}');
  });

  it('emits what is typed, but not values set from outside', async () => {
    const { props, view, onUpdate } = setup({ modelValue: 'a' });
    view.dispatch({ selection: { anchor: 1 } });
    type(view, 'b');
    expect(onUpdate).toHaveBeenLastCalledWith('ab');

    onUpdate.mockClear();
    Object.assign(props, { modelValue: 'xyz' });
    await flush();
    expect(view.state.doc.toString()).toBe('xyz');
    expect(onUpdate).not.toHaveBeenCalled();
  });

  it('inserts the picked variable at the cursor from the {x} button', async () => {
    const { root, view, onUpdate } = setup({ modelValue: 'ab' });
    view.dispatch({ selection: { anchor: 1 } });
    root.querySelector<HTMLElement>('.template-editor__insert')?.click();
    await flush();
    pickerOption('query')?.click();
    await flush();
    expect(onUpdate).toHaveBeenLastCalledWith('a{{#start.query#}}b');
    expect(view.state.selection.main.head).toBe('a{{#start.query#}}'.length);
  });

  it('opens the picker on {{ and replaces the braces with the picked variable', async () => {
    const { view, onUpdate } = setup({ modelValue: '' });
    type(view, '问 {{');
    await flush();
    pickerOption('user_id')?.click();
    await flush();
    expect(onUpdate).toHaveBeenLastCalledWith('问 {{#sys.user_id#}}');
  });

  it('offers only sys variables when trusted only', async () => {
    const { root } = setup({ trustedOnly: true });
    root.querySelector<HTMLElement>('.template-editor__insert')?.click();
    await flush();
    expect(pickerOption('user_id')).toBeDefined();
    expect(pickerOption('query')).toBeUndefined();
  });

  it('keeps a single line: Enter does nothing and pasted line breaks become spaces', () => {
    const { view, onUpdate } = setup({ modelValue: 'a' });
    const enter = new KeyboardEvent('keydown', { key: 'Enter' });
    expect(runScopeHandlers(view, enter, 'editor')).toBe(true);
    expect(view.state.doc.toString()).toBe('a');
    view.dispatch({ changes: { from: 1, insert: '\nb\r\nc' }, userEvent: 'input.paste' });
    expect(onUpdate).toHaveBeenLastCalledWith('a b c');
  });

  it('allows line breaks when multiline', () => {
    const { view, onUpdate } = setup({ modelValue: 'a', multiline: true });
    view.dispatch({ changes: { from: 1, insert: '\nb' }, userEvent: 'input.paste' });
    expect(onUpdate).toHaveBeenLastCalledWith('a\nb');
  });

  it('rejects input past the length limit', () => {
    const { view, onUpdate } = setup({ modelValue: 'abc', maxLength: 4 });
    type(view, 'de');
    expect(view.state.doc.toString()).toBe('abc');
    expect(onUpdate).not.toHaveBeenCalled();
  });

  it('is read only and has no {x} button when disabled', async () => {
    const { root, props } = setup({ modelValue: 'a', disabled: true });
    expect(root.querySelector('.cm-content')?.getAttribute('contenteditable')).toBe('false');
    expect(root.querySelector('.template-editor__insert')).toBeNull();
    Object.assign(props, { disabled: false });
    await flush();
    expect(root.querySelector('.cm-content')?.getAttribute('contenteditable')).toBe('true');
    expect(root.querySelector('.template-editor__insert')).not.toBeNull();
  });
});
