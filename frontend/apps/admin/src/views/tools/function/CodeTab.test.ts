import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  analyzeFunction,
  getFunctionDraft,
  getFunctionVersion,
  updateFunctionDraft,
} from '@/api/toolFunctions';
import { findByText, flush, mount, typeInto, unmountAll } from '@/testing';
import { dialog, formItem, inputNamed, messageTexts } from '../../models/shared/fixtures';
import CodeTab from './CodeTab.vue';
import {
  editorIn,
  functionDraft,
  functionTool,
  functionVersion,
  INPUT_SCHEMA,
  issuesProblem,
  markedTexts,
  replaceText,
} from './functionFixtures';

vi.mock('@/api/toolFunctions', async (original) => ({
  ...(await original<typeof import('@/api/toolFunctions')>()),
  getFunctionDraft: vi.fn(),
  updateFunctionDraft: vi.fn(),
  analyzeFunction: vi.fn(),
  getFunctionVersion: vi.fn(),
  publishFunction: vi.fn(),
  testFunction: vi.fn(),
}));

const MANAGER = { permissions: ['tool.read', 'tool.manage'] };

async function open(extra: Parameters<typeof functionTool>[1] = {}) {
  const onChanged = vi.fn();
  const mounted = mount(CodeTab, { tool: functionTool('fn1', extra), onChanged }, MANAGER);
  await vi.waitFor(() => expect(mounted.root.querySelector('.draft-fields')).not.toBeNull());
  return { ...mounted, onChanged };
}

function toolbarButton(root: HTMLElement, text: string): HTMLButtonElement {
  const toolbar = root.querySelector('.code-tab__toolbar') ?? root;
  return findByText(text, 'button', toolbar) as HTMLButtonElement;
}

function errorText(item: HTMLElement): string {
  return item.querySelector('.el-form-item__error')?.textContent?.trim() ?? '';
}

function field(root: HTMLElement, label: string): HTMLElement {
  const item = formItem(root, label);
  if (!item) {
    throw new Error(`没有字段：${label}`);
  }
  return item;
}

describe('CodeTab', () => {
  beforeEach(() => {
    vi.mocked(getFunctionDraft).mockReset().mockResolvedValue(functionDraft());
    vi.mocked(updateFunctionDraft)
      .mockReset()
      .mockImplementation((_draft, body) =>
        Promise.resolve(functionDraft({ ...body, etag: 'W/"draft-2"' })),
      );
    vi.mocked(analyzeFunction).mockReset();
    vi.mocked(getFunctionVersion).mockReset().mockResolvedValue(functionVersion(2));
  });

  afterEach(unmountAll);

  it('loads the draft and saves the changes with its etag', async () => {
    const { root } = await open();
    expect(getFunctionDraft).toHaveBeenCalledWith('fn1', expect.any(AbortSignal));
    expect(inputNamed('operation').value).toBe('upper');
    expect(JSON.parse(editorIn(field(root, '参数 schema'))?.state.doc.toString() ?? '')).toEqual(
      INPUT_SCHEMA,
    );
    expect(toolbarButton(root, '保存').disabled).toBe(true);

    typeInto(inputNamed('description'), '改过的说明');
    await flush();
    toolbarButton(root, '保存').click();

    await vi.waitFor(() => expect(messageTexts()).toContain('已保存'));
    expect(updateFunctionDraft).toHaveBeenCalledWith(
      expect.objectContaining({ tool_id: 'fn1', etag: 'W/"draft-1"' }),
      expect.objectContaining({
        operation: 'upper',
        description: '改过的说明',
        input_schema: INPUT_SCHEMA,
        output_schema: null,
        config_schema: {},
      }),
    );
    expect(toolbarButton(root, '保存').disabled).toBe(true);
  });

  it('masks the operation name and locks it after the first release', async () => {
    await open();
    typeInto(inputNamed('operation'), 'Get-Order');
    await flush();
    expect(inputNamed('operation').value).toBe('getorder');

    unmountAll();
    vi.mocked(getFunctionDraft).mockResolvedValue(functionDraft({ operation_locked: true }));
    await open();
    expect(inputNamed('operation').disabled).toBe(true);
  });

  it('puts the issues of a rejected save on the fields', async () => {
    vi.mocked(updateFunctionDraft).mockRejectedValue(
      issuesProblem('FUNCTION_SCHEMA_INVALID', [
        { path: '/input_schema/properties/text/type', message: '不支持的类型' },
        { path: '/allowed_domains/0', message: '不是合法的域名' },
        { path: '/source', message: '第 3 行语法错误' },
      ]),
    );
    vi.mocked(getFunctionDraft).mockResolvedValue(functionDraft({ allowed_domains: ['bad host'] }));
    const { root } = await open();
    typeInto(inputNamed('description'), '新的说明');
    await flush();
    toolbarButton(root, '保存').click();

    await vi.waitFor(() => expect(messageTexts()).toContain('schema 不合规'));
    const schema = field(root, '参数 schema');
    expect(schema.querySelector('.draft-fields__issues')?.textContent?.trim()).toBe(
      '/properties/text/type：不支持的类型',
    );
    expect(markedTexts(schema)).toEqual([['"string"', '不支持的类型']]);
    // ElFormItem 的错误文字有防抖，等它出来
    await vi.waitFor(() =>
      expect(errorText(field(root, '允许的域名'))).toBe('bad host：不是合法的域名'),
    );
    expect(field(root, '代码').textContent).toContain('第 3 行语法错误');

    replaceText(editorIn(schema), '{"type": "object"}');
    await flush();
    expect(schema.querySelector('.draft-fields__issues')).toBeNull();
    expect(field(root, '代码').textContent).toContain('第 3 行语法错误');
  });

  it('does not send schema texts that are not JSON', async () => {
    const { root } = await open();
    replaceText(editorIn(field(root, '输出 schema')), '{"type": ');
    await flush();
    toolbarButton(root, '保存').click();
    await flush();
    expect(updateFunctionDraft).not.toHaveBeenCalled();
    expect(field(root, '输出 schema').textContent).toContain('不是合法的 JSON');
  });

  it('fills the description and parameter schema from the code without saving', async () => {
    vi.mocked(analyzeFunction).mockResolvedValue({
      description: '数一数',
      input_schema: { type: 'object', properties: { n: { type: 'integer' } }, required: ['n'] },
      warnings: ['参数 flag 的注解认不出'],
    });
    const { root } = await open();
    toolbarButton(root, '从代码生成').click();

    await vi.waitFor(() => expect(inputNamed('description').value).toBe('数一数'));
    expect(analyzeFunction).toHaveBeenCalledWith('fn1', expect.stringContaining('def main'));
    const schema = field(root, '参数 schema');
    expect(JSON.parse(editorIn(schema)?.state.doc.toString() ?? '')).toMatchObject({
      required: ['n'],
    });
    expect(schema.querySelector('.draft-fields__warnings')?.textContent).toContain(
      '参数 flag 的注解认不出',
    );
    expect(updateFunctionDraft).not.toHaveBeenCalled();
    expect(toolbarButton(root, '保存').disabled).toBe(false);
  });

  it('says why the code could not be analyzed', async () => {
    vi.mocked(analyzeFunction).mockRejectedValue(
      issuesProblem('FUNCTION_ANALYZE_FAILED', [], 'ValueError：boom'),
    );
    const { root } = await open();
    toolbarButton(root, '从代码生成').click();
    await vi.waitFor(() => expect(messageTexts()).toContain('代码分析失败：ValueError：boom'));
  });

  it('saves the draft before publishing, and stays put when that fails', async () => {
    const { root } = await open();
    typeInto(inputNamed('description'), '新的说明');
    await flush();
    vi.mocked(updateFunctionDraft).mockRejectedValueOnce(
      issuesProblem('FUNCTION_SCHEMA_INVALID', [{ path: '/description', message: '太长' }]),
    );
    toolbarButton(root, '发布').click();
    await vi.waitFor(() => expect(messageTexts()).toContain('schema 不合规'));
    expect(document.querySelector('.publish-dialog')).toBeNull();

    toolbarButton(root, '发布').click();
    await vi.waitFor(() => expect(dialog()?.textContent).toContain('发布说明'));
    expect(updateFunctionDraft).toHaveBeenCalledTimes(2);
    expect(getFunctionVersion).toHaveBeenCalledWith('fn1', 'fnv_2', expect.any(AbortSignal));
  });

  it('is read-only for revoked tools', async () => {
    const { root } = await open({ status: 'revoked' });
    expect(root.querySelector('.code-tab__toolbar')).toBeNull();
    expect(inputNamed('operation').disabled).toBe(true);
  });

  it('offers a retry when the draft does not load', async () => {
    vi.mocked(getFunctionDraft).mockRejectedValueOnce(new Error('network'));
    const { root } = mount(CodeTab, { tool: functionTool('fn1') }, MANAGER);
    await vi.waitFor(() => expect(root.textContent).toContain('加载失败'));
    findByText('重试', 'button', root)?.click();
    await vi.waitFor(() => expect(inputNamed('operation').value).toBe('upper'));
  });
});
