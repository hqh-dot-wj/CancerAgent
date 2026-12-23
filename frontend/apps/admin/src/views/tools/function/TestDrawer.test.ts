import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { getFunctionVersion, testFunction } from '@/api/toolFunctions';
import { findByText, flush, mount, typeInto, unmountAll } from '@/testing';
import { drawer, inputNamed, messageTexts } from '../../models/shared/fixtures';
import {
  CONFIG_SCHEMA,
  editorIn,
  functionConfig,
  functionDraft,
  functionTool,
  functionVersion,
  issuesProblem,
  markedTexts,
  replaceText,
  stream,
  testOut,
} from './functionFixtures';
import TestDrawer from './TestDrawer.vue';

vi.mock('@/api/toolFunctions', async (original) => ({
  ...(await original<typeof import('@/api/toolFunctions')>()),
  getFunctionVersion: vi.fn(),
  testFunction: vi.fn(),
}));

type Tool = ReturnType<typeof functionTool>;
type Draft = ReturnType<typeof functionDraft>;

function open(tool: Tool = functionTool('fn1'), draft: Draft = functionDraft()) {
  return mount(TestDrawer, { modelValue: true, tool, draft });
}

function argumentsEditor() {
  return editorIn(drawer().querySelector('.el-form-item:has(.code-editor)'));
}

async function run(): Promise<void> {
  findByText('运行', 'button', drawer())?.click();
  await flush();
}

function targetButton(text: string): HTMLInputElement | null {
  const label = [...drawer().querySelectorAll('.el-radio-button')].find(
    (item) => item.textContent?.trim() === text,
  );
  return label?.querySelector('input') ?? null;
}

describe('TestDrawer', () => {
  beforeEach(() => {
    vi.mocked(getFunctionVersion).mockReset();
    vi.mocked(testFunction).mockReset().mockResolvedValue(testOut());
  });

  afterEach(unmountAll);

  it('runs the draft with arguments from the parameter schema', async () => {
    open(functionTool('fn1', { function: { ...functionTool('fn1').function!, config: null } }));
    await flush();
    expect(JSON.parse(argumentsEditor()?.state.doc.toString() ?? '')).toEqual({ text: '' });
    expect(drawer().textContent).toContain('会真实执行，包括对外的写操作');

    replaceText(argumentsEditor(), '{"text": "hi"}');
    await run();

    await vi.waitFor(() => expect(drawer().querySelector('.test-result')).not.toBeNull());
    expect(testFunction).toHaveBeenCalledWith(
      'fn1',
      { arguments: { text: 'hi' }, target: 'draft' },
      expect.any(AbortSignal),
    );
    const result = drawer().querySelector('.test-result')?.textContent ?? '';
    expect(result).toContain('成功');
    expect(result).toContain('320 ms');
    expect(result).toContain('"result": "HI"');
  });

  it('shows the error, streams and traceback of a failed run', async () => {
    vi.mocked(testFunction).mockResolvedValue(
      testOut({
        status: 'failed',
        output: null,
        error_code: 'CODE_ERROR',
        error_message: 'ValueError: boom',
        traceback: 'Traceback (most recent call last):\n  …',
        stdout: stream('working…'),
        stderr: stream('warn', true),
        output_issues: [{ path: '/result', message: '要是字符串' }],
      }),
    );
    open();
    await flush();
    await run();
    await vi.waitFor(() => expect(drawer().querySelector('.test-result')).not.toBeNull());
    const result = drawer().querySelector('.test-result')?.textContent ?? '';
    expect(result).toContain('失败');
    expect(result).toContain('代码抛出了异常：ValueError: boom');
    expect(result).toContain('/result：要是字符串');
    expect(result).toContain('working…');
    expect(result).toContain('已截断');
    expect(result).toContain('Traceback (most recent call last):');
    const labels = [...drawer().querySelectorAll('.test-result__label')].map((label) =>
      label.textContent?.trim(),
    );
    expect(labels).toEqual(['错误', '输出校验', '标准输出', '标准错误 已截断', '错误堆栈']);
  });

  it('only offers the current version once something is published', async () => {
    open(functionTool('fn1', { function: null }));
    await flush();
    expect(targetButton('当前版本')?.disabled).toBe(true);
  });

  it('switches to the current version and its schema', async () => {
    vi.mocked(getFunctionVersion).mockResolvedValue(
      functionVersion(2, {
        input_schema: { type: 'object', properties: { n: { type: 'integer' } }, required: ['n'] },
      }),
    );
    open();
    await flush();
    targetButton('当前版本')?.click();
    await vi.waitFor(() =>
      expect(JSON.parse(argumentsEditor()?.state.doc.toString() ?? '')).toEqual({ n: 0 }),
    );
    expect(getFunctionVersion).toHaveBeenCalledWith('fn1', 'fnv_2', expect.any(AbortSignal));
    await run();
    await vi.waitFor(() => expect(testFunction).toHaveBeenCalled());
    expect(vi.mocked(testFunction).mock.calls[0]?.[1]).toMatchObject({ target: 'current' });
  });

  it('fills config for this run only, starting from the tool values', async () => {
    const tool = functionTool('fn1', {
      function: {
        ...functionTool('fn1').function!,
        config: functionConfig({ secret_hints: { api_key: 'sk-…1234' } }),
      },
    });
    open(tool, functionDraft({ config_schema: CONFIG_SCHEMA }));
    await flush();
    expect(inputNamed('base_url', drawer()).value).toBe('https://api.example.com');
    expect(inputNamed('api_key', drawer()).placeholder).toBe('sk-…1234');

    typeInto(inputNamed('api_key', drawer()), 'short');
    await run();
    expect(testFunction).not.toHaveBeenCalled();
    await vi.waitFor(() => expect(drawer().textContent).toContain('至少 8 个字符'));

    typeInto(inputNamed('api_key', drawer()), 'sk-12345678');
    await run();
    await vi.waitFor(() => expect(testFunction).toHaveBeenCalled());
    expect(vi.mocked(testFunction).mock.calls[0]?.[1]).toEqual({
      arguments: { text: '' },
      target: 'draft',
      config: { base_url: 'https://api.example.com', verbose: false },
      secrets: { api_key: 'sk-12345678' },
    });
  });

  it('marks rejected arguments and config', async () => {
    vi.mocked(testFunction).mockRejectedValue(
      issuesProblem('FUNCTION_ARGUMENTS_INVALID', [
        { path: '/arguments/text', message: '要是字符串' },
        { path: '/config/base_url', message: '不是合法的地址' },
      ]),
    );
    open(functionTool('fn1'), functionDraft({ config_schema: CONFIG_SCHEMA }));
    await flush();
    replaceText(argumentsEditor(), '{"text": 1}');
    await run();

    await vi.waitFor(() => expect(messageTexts()).toContain('参数不符合参数 schema'));
    expect(markedTexts(drawer())).toEqual([['1', '要是字符串']]);
    expect(drawer().querySelector('.test-drawer__issues')?.textContent).toContain(
      '/text：要是字符串',
    );
    await vi.waitFor(() => expect(drawer().textContent).toContain('不是合法的地址'));
  });

  it('does not run arguments that are not a JSON object', async () => {
    open();
    await flush();
    replaceText(argumentsEditor(), '[1, 2]');
    await run();
    expect(testFunction).not.toHaveBeenCalled();
    expect(drawer().querySelector('.test-drawer__issues')?.textContent).toContain('要是 JSON 对象');
  });
});
