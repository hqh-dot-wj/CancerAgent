import { afterEach, describe, expect, it, vi } from 'vitest';
import { defineComponent, h, ref } from 'vue';
import type { AgentOut } from '@/api/agents';
import { findByText, flush, mount, unmountAll } from '@/testing';
import {
  type FakeDraftEditor,
  fakeDraftEditor,
  provideFakeEditor,
  sampleDraftMeta,
} from '@/testing/draftEditor';
import { canvasStub } from '@/workflow/canvas/testing/CanvasStub';
import { formStub } from '@/workflow/canvas/testing/FormStub';
import type { Issue } from '@/workflow/dsl/types';
import { type AgentTab, provideActiveTab } from '../tabs';
import BuildTab from './BuildTab.vue';

// 表单、画布、调试面板各有自己的测试：这里只看编排页签怎么摆放、怎么切换、怎么接定位和运行的桥
vi.mock('./SimpleForm.vue', () => import('@/workflow/canvas/testing/FormStub'));
vi.mock(
  '@/workflow/canvas/WorkflowCanvas.vue',
  () => import('@/workflow/canvas/testing/CanvasStub'),
);
vi.mock('../debug/DebugPanel.vue', () => import('@/workflow/canvas/testing/DebugPanelStub'));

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

const CUSTOM = { meta: sampleDraftMeta({ shape: 'custom' }) };

function setup(options: { actions?: string[]; editor?: FakeDraftEditor } = {}) {
  const editor = options.editor ?? fakeDraftEditor();
  const apply = vi.fn();
  const reload = vi.fn(() => Promise.resolve());
  const save = vi.fn(() => Promise.resolve(true));
  const mounted = mount(
    BuildTab,
    { agent: agent(options.actions) },
    {},
    { provide: [provideFakeEditor({ ...editor, apply, reload, flush: save })] },
  );
  return { ...mounted, editor, apply, reload, save };
}

function form(root: HTMLElement): HTMLElement | null {
  return root.querySelector<HTMLElement>('.simple-form-stub');
}

function canvas(root: HTMLElement): HTMLElement | null {
  return root.querySelector<HTMLElement>('.canvas-stub');
}

function debugPanel(root: HTMLElement): HTMLElement | null {
  return root.querySelector<HTMLElement>('.agent-build-tab__debug');
}

function click(root: HTMLElement, selector: string): void {
  root.querySelector<HTMLElement>(selector)?.click();
}

async function chooseMode(root: HTMLElement, text: '表单' | '画布'): Promise<void> {
  findByText(text, 'label', root)?.click();
  await flush();
}

describe('BuildTab', () => {
  afterEach(() => {
    unmountAll();
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  it('shows the form for a simple flow, with the draft, its issues and bounds', async () => {
    const { root, editor, apply } = setup();
    editor.meta.value = sampleDraftMeta({ issues: [ISSUE] });
    await flush();
    expect(form(root)?.dataset).toMatchObject({ disabled: 'false', issues: '1', bounds: 'true' });
    expect(canvas(root)).toBeNull();
    form(root)?.click();
    expect(apply).toHaveBeenCalledWith({ type: 'node.title', nodeId: 'agent', title: 'x' });
    editor.readonlyFlag.value = true;
    await flush();
    expect(form(root)?.dataset.disabled).toBe('true');
  });

  it('switches to the canvas, and saves before going back to the form', async () => {
    const { root, apply, save } = setup();
    await chooseMode(root, '画布');
    expect(form(root)).toBeNull();
    expect(canvas(root)?.dataset).toMatchObject({
      readonly: 'false',
      issues: '0',
      bounds: 'true',
      run: 'true',
    });
    click(root, '.canvas-stub__apply');
    expect(apply).toHaveBeenCalledTimes(1);
    save.mockResolvedValueOnce(false);
    await chooseMode(root, '表单');
    expect(save).toHaveBeenCalledTimes(1);
    expect(canvas(root)).not.toBeNull();
    await chooseMode(root, '表单');
    expect(save).toHaveBeenCalledTimes(2);
    expect(form(root)).not.toBeNull();
  });

  it('shows a custom flow on the canvas only', () => {
    const { root } = setup({ editor: fakeDraftEditor(CUSTOM) });
    expect(canvas(root)).not.toBeNull();
    expect(form(root)).toBeNull();
    expect(findByText('表单', 'label', root)).toBeUndefined();
  });

  it('offers a retry when the draft did not load', () => {
    const { root, reload } = setup({ editor: fakeDraftEditor({ graph: null, meta: null }) });
    expect(root.textContent).toContain('加载失败');
    expect(findByText('画布', 'label', root)).toBeUndefined();
    findByText('重试', 'button', root)?.click();
    expect(reload).toHaveBeenCalledTimes(1);
  });

  it('keeps the debug panel mounted with edit and only hides it', async () => {
    const { root } = setup();
    const panel = debugPanel(root);
    expect(panel?.querySelector('.debug-stub')).not.toBeNull();
    expect(panel?.style.display).toBe('none');
    findByText('调试', 'button', root)?.click();
    await flush();
    expect(panel?.style.display).toBe('');
    findByText('调试', 'button', root)?.click();
    await flush();
    expect(panel?.isConnected).toBe(true);
    expect(panel?.style.display).toBe('none');
  });

  it('has no debug panel without edit, and the canvas is read-only', async () => {
    const { root } = setup({ actions: ['view'], editor: fakeDraftEditor({ readonly: true }) });
    expect(findByText('调试', 'button', root)).toBeUndefined();
    expect(debugPanel(root)).toBeNull();
    await chooseMode(root, '画布');
    expect(canvas(root)?.dataset.readonly).toBe('true');
  });

  it('opens the debug panel when the canvas starts a run', async () => {
    const { root } = setup();
    await chooseMode(root, '画布');
    click(root, '.canvas-stub__test');
    await flush();
    expect(debugPanel(root)?.style.display).toBe('');
    expect(findByText('调试', 'button', root)?.getAttribute('aria-pressed')).toBe('true');
  });

  it('tidies up and toggles the flow settings on the canvas', async () => {
    const arrange = vi.spyOn(canvasStub, 'arrange');
    const { root } = setup();
    await chooseMode(root, '画布');
    findByText('整理', 'button', root)?.click();
    expect(arrange).toHaveBeenCalledTimes(1);
    findByText('流程设置', 'button', root)?.click();
    await flush();
    expect(findByText('流程设置', 'button', root)?.getAttribute('aria-pressed')).toBe('true');
  });

  it('keeps the node panel and the debug panel side by side on a wide window', async () => {
    const { root } = setup();
    await chooseMode(root, '画布');
    click(root, '.canvas-stub__panel');
    findByText('调试', 'button', root)?.click();
    await flush();
    expect(canvas(root)?.dataset.panel).toBe('true');
    expect(debugPanel(root)?.style.display).toBe('');
  });

  it('opens only one of the node panel and the debug panel on a narrow window', async () => {
    vi.stubGlobal('matchMedia', (media: string) => ({
      matches: true,
      media,
      addEventListener: () => undefined,
      removeEventListener: () => undefined,
    }));
    const { root } = setup();
    await chooseMode(root, '画布');
    click(root, '.canvas-stub__panel');
    await flush();
    findByText('调试', 'button', root)?.click();
    await flush();
    expect(canvas(root)?.dataset.panel).toBe('false');
    click(root, '.canvas-stub__panel');
    await flush();
    expect(debugPanel(root)?.style.display).toBe('none');
  });

  it('locates a requested issue in the form, or opens the issue list when the form lacks it', async () => {
    const focus = vi.spyOn(formStub, 'focusField').mockReturnValueOnce(true);
    const { editor } = setup();
    editor.requestFocus(ISSUE);
    await flush();
    expect(focus).toHaveBeenLastCalledWith('agent', '/config/query');
    expect(editor.focusRequest.value).toBeNull();
    expect(editor.issueListOpen.value).toBe(false);
    editor.requestFocus({ ...ISSUE, node_id: null, path: null });
    await flush();
    expect(focus).toHaveBeenLastCalledWith(null, null);
    expect(editor.issueListOpen.value).toBe(true);
    expect(editor.focusRequest.value).toBeNull();
  });

  it('locates on the canvas in canvas mode', async () => {
    const onCanvas = vi.spyOn(canvasStub, 'focusField').mockReturnValue(true);
    const inForm = vi.spyOn(formStub, 'focusField');
    const { root, editor } = setup();
    await chooseMode(root, '画布');
    editor.requestFocus(ISSUE);
    await flush();
    expect(onCanvas).toHaveBeenCalledWith('agent', '/config/query');
    expect(inForm).not.toHaveBeenCalled();
    expect(editor.issueListOpen.value).toBe(false);
  });

  it('locates a custom flow on the canvas, or opens the issue list', async () => {
    const onCanvas = vi.spyOn(canvasStub, 'focusField');
    const { editor } = setup({ editor: fakeDraftEditor(CUSTOM) });
    editor.requestFocus(ISSUE);
    await flush();
    expect(onCanvas).toHaveBeenCalledWith('agent', '/config/query');
    expect(editor.issueListOpen.value).toBe(true);
  });

  it('waits until the tab is shown before locating', async () => {
    const focus = vi.spyOn(formStub, 'focusField');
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
    expect(focus).not.toHaveBeenCalled();
    focus.mockReturnValueOnce(true);
    active.value = 'build';
    await flush();
    expect(focus).toHaveBeenCalledWith('agent', '/config/query');
    expect(editor.focusRequest.value).toBeNull();
  });
});
