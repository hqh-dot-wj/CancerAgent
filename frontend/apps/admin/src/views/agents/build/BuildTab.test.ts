import { afterEach, describe, expect, it, vi } from 'vitest';
import { defineComponent, h, ref } from 'vue';
import type { AgentOut } from '@/api/agents';
import { findByText, flush, mount, unmountAll } from '@/testing';
import { fakeDraftEditor, provideFakeEditor, sampleDraftMeta } from '@/testing/draftEditor';
import type { Issue } from '@/workflow/dsl/types';
import { type AgentTab, provideActiveTab } from '../tabs';
import BuildTab from './BuildTab.vue';

const form = vi.hoisted(() => ({
  focusField: vi.fn<(node: string | null, path: string | null) => boolean>(),
}));

// 表单、调试面板各有自己的测试：这里只看编排页签怎么摆放、怎么接定位
vi.mock('./SimpleForm.vue', async () => {
  const { defineComponent: define, h: render } = await import('vue');
  return {
    default: define({
      name: 'SimpleForm',
      props: {
        graph: { type: Object, required: true },
        disabled: { type: Boolean, default: false },
        issues: { type: Array, default: undefined },
        limitBounds: { type: Object, default: null },
      },
      emits: ['apply'],
      setup(props, { emit, expose }) {
        expose({ focusField: form.focusField });
        return () =>
          render('button', {
            class: 'simple-form-stub',
            'data-disabled': String(props.disabled),
            'data-issues': String(props.issues?.length ?? 'none'),
            'data-bounds': String(Boolean(props.limitBounds)),
            onClick: () => emit('apply', { type: 'node.title', nodeId: 'agent', title: 'x' }),
          });
      },
    }),
  };
});

vi.mock('../debug/DebugPanel.vue', async () => {
  const { defineComponent: define, h: render } = await import('vue');
  return {
    default: define({
      name: 'DebugPanel',
      setup: () => () => render('div', { class: 'debug-stub' }),
    }),
  };
});

function agent(actions: string[] = ['view', 'edit']): AgentOut {
  return { id: 'a1', name: '客服', kind: 'chat', my_actions: actions } as unknown as AgentOut;
}

const ISSUE: Issue = {
  code: 'FIELD_INVALID',
  level: 'error',
  message: 'invalid',
  node_id: 'agent',
  path: '/config/query',
};

function setup(options: { actions?: string[]; editor?: ReturnType<typeof fakeDraftEditor> } = {}) {
  const editor = options.editor ?? fakeDraftEditor();
  const apply = vi.fn();
  const reload = vi.fn(() => Promise.resolve());
  const mounted = mount(
    BuildTab,
    { agent: agent(options.actions) },
    {},
    { provide: [provideFakeEditor({ ...editor, apply, reload })] },
  );
  return { ...mounted, editor, apply, reload };
}

function stub(root: HTMLElement): HTMLElement | null {
  return root.querySelector<HTMLElement>('.simple-form-stub');
}

describe('BuildTab', () => {
  afterEach(() => {
    unmountAll();
    form.focusField.mockReset();
  });

  it('shows the form with the draft, its issues and bounds, and applies its changes', async () => {
    const { root, editor, apply } = setup();
    editor.meta.value = sampleDraftMeta({ issues: [ISSUE] });
    await flush();
    expect(stub(root)?.dataset).toMatchObject({ disabled: 'false', issues: '1', bounds: 'true' });
    stub(root)?.click();
    expect(apply).toHaveBeenCalledWith({ type: 'node.title', nodeId: 'agent', title: 'x' });
    editor.readonlyFlag.value = true;
    await flush();
    expect(stub(root)?.dataset.disabled).toBe('true');
  });

  it('says a custom flow can only be edited on the canvas', () => {
    const { root } = setup({
      editor: fakeDraftEditor({ meta: sampleDraftMeta({ shape: 'custom' }) }),
    });
    expect(root.textContent).toContain('这个流程只能在画布里编辑');
    expect(stub(root)).toBeNull();
  });

  it('offers a retry when the draft did not load', () => {
    const { root, reload } = setup({ editor: fakeDraftEditor({ graph: null, meta: null }) });
    expect(root.textContent).toContain('加载失败');
    findByText('重试', 'button', root)?.click();
    expect(reload).toHaveBeenCalledTimes(1);
  });

  it('mounts the debug panel on first open and only hides it afterwards', async () => {
    const { root } = setup();
    expect(root.querySelector('.debug-stub')).toBeNull();
    findByText('调试', 'button', root)?.click();
    await flush();
    const panel = root.querySelector<HTMLElement>('.agent-build-tab__debug');
    expect(panel?.querySelector('.debug-stub')).not.toBeNull();
    findByText('调试', 'button', root)?.click();
    await flush();
    expect(panel?.isConnected).toBe(true);
    expect(panel?.style.display).toBe('none');
  });

  it('has no debug panel without edit', () => {
    const { root } = setup({ actions: ['view'] });
    expect(findByText('调试', 'button', root)).toBeUndefined();
    expect(root.querySelector('.agent-build-tab__debug')).toBeNull();
  });

  it('locates a requested issue in the form, or opens the issue list when the form lacks it', async () => {
    const { editor } = setup();
    form.focusField.mockReturnValueOnce(true);
    editor.requestFocus(ISSUE);
    await flush();
    expect(form.focusField).toHaveBeenLastCalledWith('agent', '/config/query');
    expect(editor.focusRequest.value).toBeNull();
    expect(editor.issueListOpen.value).toBe(false);
    form.focusField.mockReturnValueOnce(false);
    editor.requestFocus({ ...ISSUE, node_id: null, path: null });
    await flush();
    expect(form.focusField).toHaveBeenLastCalledWith(null, null);
    expect(editor.issueListOpen.value).toBe(true);
    expect(editor.focusRequest.value).toBeNull();
  });

  it('opens the issue list for a custom flow, which has no form', async () => {
    const { editor } = setup({
      editor: fakeDraftEditor({ meta: sampleDraftMeta({ shape: 'custom' }) }),
    });
    editor.requestFocus(ISSUE);
    await flush();
    expect(form.focusField).not.toHaveBeenCalled();
    expect(editor.issueListOpen.value).toBe(true);
  });

  it('waits until the tab is shown before locating', async () => {
    const editor = fakeDraftEditor();
    const active = ref<AgentTab | undefined>('versions');
    const Host = defineComponent({
      setup() {
        provideActiveTab(active);
        return () => h(BuildTab, { agent: agent() });
      },
    });
    editor.requestFocus(ISSUE);
    mount(Host, {}, {}, { provide: [provideFakeEditor(editor)] });
    await flush();
    expect(form.focusField).not.toHaveBeenCalled();
    form.focusField.mockReturnValueOnce(true);
    active.value = 'build';
    await flush();
    expect(form.focusField).toHaveBeenCalledWith('agent', '/config/query');
    expect(editor.focusRequest.value).toBeNull();
  });
});
