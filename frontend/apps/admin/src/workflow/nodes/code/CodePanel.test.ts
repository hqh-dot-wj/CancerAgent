import { language } from '@codemirror/language';
import { EditorView } from '@codemirror/view';
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import { findByText, flush, typeInto, unmountAll } from '@/testing';
import {
  changeNumber,
  chainGraph,
  choose,
  fieldError,
  inputOf,
  lastCall,
  mountNode,
  stubLayout,
} from '@/workflow/controls/nodeTesting';
import type { AnyNode, Issue, NodeOf } from '@/workflow/dsl/types';
import { codeSpec } from '.';
import { CODE_INPUTS_MAX, CODE_OUTPUTS_MAX, type CodeConfig, DEFAULT_CODE } from './code';
import CodePanel from './CodePanel.vue';

const listUsableModels = vi.fn();
const listUsableRoutes = vi.fn();

vi.mock('@/api/modelHub', async (original) => ({
  ...(await original<typeof import('@/api/modelHub')>()),
  listUsableModels: (...args: unknown[]) => listUsableModels(...args),
  listUsableRoutes: (...args: unknown[]) => listUsableRoutes(...args),
}));

const NODE_ID = 'code_1';
const START: AnyNode = {
  id: 'start',
  type: 'start',
  title: '',
  config: {
    inputs: [{ name: 'doc', label: '文档', type: 'string', required: true, description: '' }],
  },
};

function codeNode(config: Partial<CodeConfig> = {}): NodeOf<'code'> {
  const base = codeSpec.defaultConfig({ kind: 'task' });
  return { id: NODE_ID, type: 'code', title: '', config: { ...base, ...config } };
}

function op(path: (string | number)[], value: unknown) {
  return { type: 'node.config', nodeId: NODE_ID, path, value };
}

function setupPanel(node: NodeOf<'code'>, extra: Record<string, unknown> = {}) {
  const onApply = vi.fn();
  const graph = chainGraph('task', [START, node]);
  const mounted = mountNode(CodePanel, { graph, node, disabled: false, onApply, ...extra });
  return { ...mounted, onApply };
}

/** scope 里的 CodeMirror 编辑器 */
function editorIn(scope: ParentNode | null | undefined): EditorView | null {
  const dom = scope?.querySelector<HTMLElement>('.cm-editor');
  return dom ? EditorView.findFromDOM(dom) : null;
}

function inputs(label: string): HTMLInputElement[] {
  return [...document.querySelectorAll<HTMLInputElement>(`input[aria-label="${label}"]`)];
}

function button(label: string): HTMLButtonElement | null {
  return document.querySelector<HTMLButtonElement>(`button[aria-label="${label}"]`);
}

function largeDialog(): HTMLElement | null {
  return document.querySelector<HTMLElement>('.el-dialog.is-fullscreen');
}

/** 打开下拉，列出选项的文字 */
async function optionsOf(label: string): Promise<string[]> {
  const select = inputOf(label);
  select?.closest('.el-select')?.querySelector<HTMLElement>('.el-select__wrapper')?.click();
  await flush();
  const list = document.getElementById(select?.getAttribute('aria-controls') ?? '');
  const items = [...(list?.querySelectorAll('.el-select-dropdown__item') ?? [])];
  return items.map((item) => item.textContent?.trim() ?? '');
}

describe('code node panel', () => {
  beforeAll(() => {
    stubLayout();
  });

  beforeEach(() => {
    listUsableModels.mockResolvedValue([]);
    listUsableRoutes.mockResolvedValue([]);
  });

  afterEach(() => {
    unmountAll();
    vi.clearAllMocks();
  });

  it('edits the code in a Python editor', async () => {
    const { root, onApply } = setupPanel(codeNode());
    await flush();
    const view = editorIn(root.querySelector('.code-field'));
    expect(view?.state.doc.toString()).toBe(DEFAULT_CODE);
    expect(view?.state.facet(language)?.name).toBe('python');
    view?.dispatch({ changes: { from: 0, insert: 'import math\n' }, userEvent: 'input.type' });
    expect(lastCall(onApply)).toEqual(op(['code'], `import math\n${DEFAULT_CODE}`));
  });

  it('follows code changed elsewhere without sending it back', async () => {
    const { root, props, onApply } = setupPanel(codeNode());
    await flush();
    props.node = codeNode({ code: 'def main() -> dict:\n    return {}\n' });
    await flush();
    expect(editorIn(root)?.state.doc.toString()).toBe('def main() -> dict:\n    return {}\n');
    expect(onApply).not.toHaveBeenCalled();
  });

  it('refuses an edit that makes the code too long', async () => {
    const { root, onApply } = setupPanel(codeNode());
    await flush();
    const view = editorIn(root);
    view?.dispatch({ changes: { from: 0, insert: 'x'.repeat(65536) }, userEvent: 'input.paste' });
    expect(view?.state.doc.toString()).toBe(DEFAULT_CODE);
    expect(onApply).not.toHaveBeenCalled();
  });

  it('enlarges the code into a full-screen editor on the same value', async () => {
    const { root, props, onApply } = setupPanel(codeNode());
    await flush();
    button('放大')?.click();
    const large = await vi.waitFor(() => {
      const view = editorIn(largeDialog());
      expect(view).not.toBeNull();
      return view as EditorView;
    });
    expect(largeDialog()?.querySelector('.el-dialog__title')?.textContent).toBe('代码');
    expect(large.state.doc.toString()).toBe(DEFAULT_CODE);

    large.dispatch({ changes: { from: 0, insert: '# 大\n' }, userEvent: 'input.type' });
    expect(lastCall(onApply)).toEqual(op(['code'], `# 大\n${DEFAULT_CODE}`));
    // 面板跟着新值走：画布把操作写回节点
    props.node = codeNode({ code: `# 大\n${DEFAULT_CODE}` });
    await flush();
    expect(editorIn(root.querySelector('.code-field'))?.state.doc.toString()).toBe(
      `# 大\n${DEFAULT_CODE}`,
    );
  });

  it('edits the timeout in seconds and stores milliseconds', async () => {
    const { onApply } = setupPanel(codeNode());
    await flush();
    const timeout = inputOf('超时（秒）');
    expect(timeout?.value).toBe('30');
    expect(timeout?.getAttribute('aria-valuemin')).toBe('1');
    expect(timeout?.getAttribute('aria-valuemax')).toBe('300');
    changeNumber('超时（秒）', '45');
    expect(lastCall(onApply)).toEqual(op(['timeout_ms'], 45000));
  });

  it('adds, renames, fills and removes inputs', async () => {
    const { root, onApply } = setupPanel(codeNode());
    await flush();
    findByText('添加输入', 'button', root)?.click();
    expect(lastCall(onApply)).toEqual(
      op(
        ['inputs'],
        [
          { name: 'arg1', value: null },
          { name: 'arg2', value: null },
        ],
      ),
    );
    typeInto(inputs('参数名')[0]!, 'Doc-Text');
    expect(lastCall(onApply)).toEqual(op(['inputs', 0, 'name'], 'doctext'));
    // Python 的参数不声明类型：常量按文本填，也能换成任意类型的变量
    typeInto(inputs('取值')[0]!, '你好');
    expect(lastCall(onApply)).toEqual(op(['inputs', 0, 'value'], { value: '你好' }));
    root.querySelector<HTMLButtonElement>('.code-inputs__remove')?.click();
    expect(lastCall(onApply)).toEqual(op(['inputs'], []));
  });

  it('marks keywords and repeated names of the inputs in place', async () => {
    setupPanel(
      codeNode({
        inputs: [
          { name: 'class', value: null },
          { name: 'arg1', value: { ref: ['start', 'doc'] } },
          { name: 'arg1', value: { value: 2 } },
        ],
      }),
    );
    await vi.waitFor(() => {
      expect(fieldError(NODE_ID, '/config/inputs/0/name')).toBe('保留名');
    });
    expect(fieldError(NODE_ID, '/config/inputs/1/name')).toBe('');
    expect(fieldError(NODE_ID, '/config/inputs/2/name')).toBe('重名');
    expect(document.querySelector('.variable-select__value')?.textContent).toBe('开始 / doc');
    // 已填的数字常量照样用数字框
    expect(inputs('取值').at(-1)?.closest('.el-input-number')).not.toBeNull();
  });

  it('adds outputs, types them without files and marks reserved names', async () => {
    const outputs: CodeConfig['outputs'] = [
      { name: 'result', type: 'string' },
      { name: 'error_code', type: 'string' },
      { name: 'result', type: 'number' },
    ];
    const { root, onApply } = setupPanel(codeNode({ outputs }));
    await vi.waitFor(() => {
      expect(fieldError(NODE_ID, '/config/outputs/1/name')).toBe('保留名');
    });
    expect(fieldError(NODE_ID, '/config/outputs/2/name')).toBe('重名');

    const types = await optionsOf('类型');
    expect(types).toHaveLength(8);
    expect(types).not.toContain('文件');
    expect(types).not.toContain('文件列表');
    await choose('类型', '对象列表');
    expect(lastCall(onApply)).toEqual(op(['outputs', 0, 'type'], 'array[object]'));

    typeInto(inputs('输出名')[0]!, 'Score');
    expect(lastCall(onApply)).toEqual(op(['outputs', 0, 'name'], 'score'));
    findByText('添加输出', 'button', root)?.click();
    expect(lastCall(onApply)).toEqual(
      op(['outputs'], [...outputs, { name: 'result1', type: 'string' }]),
    );
  });

  it('stops adding at the limits', async () => {
    const many = Array.from({ length: CODE_INPUTS_MAX }, (_, index) => ({
      name: `arg${index + 1}`,
      value: null,
    }));
    const declared = Array.from({ length: CODE_OUTPUTS_MAX }, (_, index) => ({
      name: `out${index + 1}`,
      type: 'string' as const,
    }));
    const { root } = setupPanel(codeNode({ inputs: many, outputs: declared }));
    await flush();
    expect(findByText('添加输入', 'button', root)?.hasAttribute('disabled')).toBe(true);
    expect(findByText('添加输出', 'button', root)?.hasAttribute('disabled')).toBe(true);
  });

  it('says so when there are no inputs or outputs', async () => {
    const { root } = setupPanel(codeNode({ inputs: [], outputs: [] }));
    await flush();
    expect(findByText('暂无输入', 'p', root)).toBeDefined();
    expect(findByText('暂无输出', 'p', root)).toBeDefined();
  });

  it('shows the issues of the saved draft under their fields', async () => {
    const issue = (path: string, code: Issue['code']): Issue => ({
      code,
      level: 'error',
      node_id: NODE_ID,
      path,
      message: '',
      params: {},
    });
    setupPanel(codeNode({ code: '' }), {
      issues: [
        issue('/config/code', 'FIELD_REQUIRED'),
        issue('/config/inputs/0/value', 'FIELD_REQUIRED'),
      ],
    });
    await vi.waitFor(() => {
      expect(fieldError(NODE_ID, '/config/code')).toBe('必填项未填写');
    });
    expect(fieldError(NODE_ID, '/config/inputs/0/value')).toBe('必填项未填写');
  });

  it('read-only panel emits nothing, but the code can still be enlarged', async () => {
    const { root, onApply } = setupPanel(codeNode(), { disabled: true });
    await flush();
    expect(editorIn(root)?.state.readOnly).toBe(true);
    const controls = [...root.querySelectorAll<HTMLInputElement>('input, button')];
    const enabled = controls.filter((control) => !control.disabled);
    expect(enabled.map((control) => control.getAttribute('aria-label'))).toEqual(['放大']);

    button('放大')?.click();
    const large = await vi.waitFor(() => {
      const view = editorIn(largeDialog());
      expect(view).not.toBeNull();
      return view as EditorView;
    });
    expect(large.state.readOnly).toBe(true);
    expect(onApply).not.toHaveBeenCalled();
  });
});
