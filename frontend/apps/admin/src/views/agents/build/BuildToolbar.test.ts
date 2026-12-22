import { afterEach, describe, expect, it, vi } from 'vitest';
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

function setup(options: { editable?: boolean; issues?: Issue[]; debugOpen?: boolean } = {}) {
  const editor = fakeDraftEditor();
  const flushDraft = vi.fn(() => Promise.resolve(true));
  const spied = { ...editor, flush: flushDraft };
  if (options.issues) {
    editor.showIssues(options.issues);
    editor.issueListOpen.value = false;
  }
  const onDebug = vi.fn();
  const mounted = mount(
    BuildToolbar,
    {
      editable: options.editable ?? true,
      debugOpen: options.debugOpen ?? false,
      'onUpdate:debugOpen': onDebug,
    },
    {},
    { provide: [provideFakeEditor(spied)] },
  );
  return { ...mounted, editor, flushDraft, onDebug };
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
});
