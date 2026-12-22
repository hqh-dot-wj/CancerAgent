import { afterEach, describe, expect, it, vi } from 'vitest';
import { ref } from 'vue';
import { findByText, flush, mount, unmountAll } from '@/testing';
import { fakeDraftEditor, provideFakeEditor } from '@/testing/draftEditor';
import type { Issue } from '@/workflow/dsl/types';
import type { SaveStatus } from '@/workflow/editor/context';
import BuildToolbar from './BuildToolbar.vue';

// 问题列表是 FA2a 的：这里只看工具栏把什么交给它、怎么接它的 locate
vi.mock('@/workflow/editor/IssueList.vue', async () => {
  const { defineComponent, h } = await import('vue');
  return {
    default: defineComponent({
      name: 'IssueList',
      props: {
        issues: { type: Array, required: true },
        graph: { type: Object, default: null },
      },
      emits: ['locate'],
      setup(props, { emit }) {
        return () =>
          h(
            'ul',
            { class: 'issue-list-stub' },
            props.issues.map((item, index) =>
              h('li', { key: index }, [
                h(
                  'button',
                  { type: 'button', onClick: () => emit('locate', item) },
                  `定位${index}`,
                ),
              ]),
            ),
          );
      },
    }),
  };
});

function issue(level: Issue['level'], path = '/config/query'): Issue {
  return { code: 'FIELD_INVALID', level, message: 'invalid', node_id: 'agent', path };
}

interface SetupOptions {
  editable?: boolean;
  issues?: Issue[];
  debugOpen?: boolean;
  switchable?: boolean;
  canvas?: boolean;
}

function setup(options: SetupOptions = {}) {
  const editor = fakeDraftEditor();
  const flushDraft = vi.fn(() => Promise.resolve(true));
  const history = { canUndo: ref(false), canRedo: ref(false), undo: vi.fn(), redo: vi.fn() };
  const spied = { ...editor, ...history, flush: flushDraft };
  if (options.issues) {
    editor.showIssues(options.issues);
    editor.issueListOpen.value = false;
  }
  const events = { onDebug: vi.fn(), onMode: vi.fn(), onArrange: vi.fn(), onSettings: vi.fn() };
  const mounted = mount(
    BuildToolbar,
    {
      editable: options.editable ?? true,
      switchable: options.switchable ?? false,
      canvas: options.canvas ?? false,
      settingsOpen: false,
      debugOpen: options.debugOpen ?? false,
      'onUpdate:debugOpen': events.onDebug,
      onMode: events.onMode,
      onArrange: events.onArrange,
      onSettings: events.onSettings,
    },
    {},
    { provide: [provideFakeEditor(spied)] },
  );
  return { ...mounted, ...events, editor, history, flushDraft };
}

function saveText(root: HTMLElement): string {
  return root.querySelector('.build-toolbar__save')?.textContent?.trim() ?? '';
}

function issuesButton(root: HTMLElement): HTMLElement | null {
  return root.querySelector<HTMLElement>('.build-toolbar__issues');
}

describe('BuildToolbar', () => {
  afterEach(() => {
    unmountAll();
  });

  it('shows the save status in short words, with retry when saving failed', async () => {
    const { root, editor, flushDraft } = setup();
    const shown: Record<SaveStatus, string> = {
      idle: '已保存',
      saving: '保存中',
      saved: '已保存',
      failed: '保存失败',
    };
    for (const [status, text] of Object.entries(shown)) {
      editor.saveStatus.value = status as SaveStatus;
      await flush();
      expect(saveText(root)).toBe(text);
    }
    findByText('重试', 'button', root)?.click();
    expect(flushDraft).toHaveBeenCalledTimes(1);
    editor.saveStatus.value = 'saved';
    await flush();
    expect(findByText('重试', 'button', root)).toBeUndefined();
  });

  it('has no save status or debug button without edit', () => {
    const { root } = setup({ editable: false, issues: [issue('error')] });
    expect(root.querySelector('.build-toolbar__save')).toBeNull();
    expect(findByText('调试', 'button', root)).toBeUndefined();
    expect(issuesButton(root)?.textContent?.trim()).toBe('问题 1');
  });

  it('counts issues in red when any is an error, yellow when all are warnings, and hides without', async () => {
    const red = setup({ issues: [issue('warning'), issue('error')] });
    expect(issuesButton(red.root)?.textContent?.trim()).toBe('问题 2');
    expect(issuesButton(red.root)?.classList.contains('el-button--danger')).toBe(true);
    unmountAll();
    const yellow = setup({ issues: [issue('warning')] });
    expect(issuesButton(yellow.root)?.classList.contains('el-button--warning')).toBe(true);
    unmountAll();
    const none = setup();
    await flush();
    expect(issuesButton(none.root)).toBeNull();
  });

  it('opens the issue list from the button', async () => {
    const { root, editor } = setup({ issues: [issue('error')] });
    issuesButton(root)?.click();
    await flush();
    expect(editor.issueListOpen.value).toBe(true);
  });

  it('shows the list when the editor opens it, and locates through the editor', async () => {
    const issues = [issue('error'), issue('warning', '/config/system_prompt')];
    const { editor } = setup({ issues });
    editor.showIssues(issues);
    await flush();
    const list = document.querySelector('.issue-list-stub');
    expect(list?.closest('[aria-hidden]')?.getAttribute('aria-hidden')).toBe('false');
    findByText('定位1', 'button')?.click();
    expect(editor.focusRequest.value).toEqual(issues[1]);
  });

  it('toggles the debug panel', async () => {
    const { root, props, onDebug } = setup();
    findByText('调试', 'button', root)?.click();
    expect(onDebug).toHaveBeenLastCalledWith(true);
    Object.assign(props, { debugOpen: true });
    await flush();
    const button = findByText('调试', 'button', root);
    expect(button?.getAttribute('aria-pressed')).toBe('true');
    button?.click();
    expect(onDebug).toHaveBeenLastCalledWith(false);
  });

  it('switches between form and canvas when the flow is simple', async () => {
    const { root, props, onMode } = setup({ switchable: true });
    const mode = (label: string) => findByText(label, 'label', root);
    expect(mode('表单')?.classList.contains('is-active')).toBe(true);
    mode('画布')?.click();
    await flush();
    expect(onMode).toHaveBeenLastCalledWith(true);
    Object.assign(props, { canvas: true });
    await flush();
    mode('表单')?.click();
    await flush();
    expect(onMode).toHaveBeenLastCalledWith(false);
    Object.assign(props, { switchable: false });
    await flush();
    expect(mode('画布')).toBeUndefined();
  });

  it('has no canvas tools in form mode', () => {
    const { root } = setup();
    expect(root.querySelector('.build-toolbar__undo')).toBeNull();
    expect(findByText('整理', 'button', root)).toBeUndefined();
    expect(findByText('流程设置', 'button', root)).toBeUndefined();
  });

  it('undoes and redoes on the canvas while the history allows', async () => {
    const { root, history } = setup({ canvas: true });
    const undo = root.querySelector<HTMLButtonElement>('.build-toolbar__undo');
    const redo = root.querySelector<HTMLButtonElement>('.build-toolbar__redo');
    expect(undo?.getAttribute('aria-label')).toBe('撤销');
    expect(undo?.disabled).toBe(true);
    expect(redo?.disabled).toBe(true);
    history.canUndo.value = true;
    await flush();
    undo?.click();
    expect(history.undo).toHaveBeenCalledTimes(1);
    history.canRedo.value = true;
    await flush();
    redo?.click();
    expect(history.redo).toHaveBeenCalledTimes(1);
  });

  it('tidies up and opens the flow settings on the canvas', async () => {
    const { root, props, onArrange, onSettings } = setup({ canvas: true });
    findByText('整理', 'button', root)?.click();
    expect(onArrange).toHaveBeenCalledTimes(1);
    findByText('流程设置', 'button', root)?.click();
    expect(onSettings).toHaveBeenCalledTimes(1);
    Object.assign(props, { settingsOpen: true });
    await flush();
    expect(findByText('流程设置', 'button', root)?.getAttribute('aria-pressed')).toBe('true');
  });

  it('only shows the flow settings on a read-only canvas', () => {
    const { root } = setup({ canvas: true, editable: false });
    expect(findByText('流程设置', 'button', root)).toBeDefined();
    expect(root.querySelector('.build-toolbar__undo')).toBeNull();
    expect(findByText('整理', 'button', root)).toBeUndefined();
  });
});
