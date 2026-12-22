import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { findByText, flush, typeInto, unmountAll } from '@/testing';
import type { AnyNode, ErrorPolicy, Issue, NodeOf } from '../dsl/types';
import ErrorPolicyFields from './ErrorPolicyFields.vue';
import { newFieldDecl } from './fieldDecl';
import {
  allDisabled,
  chainGraph,
  changeNumber,
  choose,
  fieldError,
  fieldOf,
  inputOf,
  lastCall,
  mountNode,
} from './nodeTesting';

const listUsableModels = vi.fn();
const listUsableRoutes = vi.fn();

vi.mock('@/api/modelHub', async (original) => ({
  ...(await original<typeof import('@/api/modelHub')>()),
  listUsableModels: (...args: unknown[]) => listUsableModels(...args),
  listUsableRoutes: (...args: unknown[]) => listUsableRoutes(...args),
}));

const START: AnyNode = { id: 'start', type: 'start', title: '', config: { inputs: [] } };

/** 大模型节点：JSON 输出，每个字段一个同名输出（text 之外） */
function llm(policy: ErrorPolicy | null = null): AnyNode {
  return {
    id: 'llm',
    type: 'llm',
    title: '',
    error_policy: policy,
    config: {
      model: { model_or_route: 'm', params: {} },
      prompt: '',
      response_format: {
        kind: 'json',
        fields: [
          newFieldDecl('score', 'number'),
          newFieldDecl('tags', 'array[string]'),
          newFieldDecl('meta', 'object'),
        ],
      },
    },
  } as AnyNode;
}

function classifier(policy: ErrorPolicy | null = null): NodeOf<'question_classifier'> {
  return {
    id: 'qc',
    type: 'question_classifier',
    title: '',
    error_policy: policy,
    config: {
      query: '{{#sys.query#}}',
      instruction: '',
      history_turns: 0,
      model: { model_or_route: 'm', params: {} },
      classes: [
        { id: 'c_refund', name: '退款', description: '' },
        { id: 'c_other', name: '其他', description: '' },
      ],
    },
  };
}

function setup(node: AnyNode, extra: { disabled?: boolean; issues?: Issue[] } = {}) {
  const onApply = vi.fn();
  const graph = chainGraph('chat', [START, node]);
  const mounted = mountNode(ErrorPolicyFields, {
    graph,
    node,
    disabled: extra.disabled ?? false,
    onApply,
    issues: extra.issues ?? [],
  });
  return { ...mounted, onApply };
}

function op(nodeId: string, path: (string | number)[], value: unknown) {
  return { type: 'node.errorPolicy', nodeId, path, value };
}

function radio(label: string): HTMLElement | undefined {
  return findByText(label, '.el-radio');
}

function checkedRadio(root: HTMLElement): string {
  return root.querySelector('.el-radio.is-checked')?.textContent?.trim() ?? '';
}

describe('error policy fields', () => {
  beforeEach(() => {
    listUsableModels.mockResolvedValue([]);
    listUsableRoutes.mockResolvedValue([]);
  });

  afterEach(() => {
    unmountAll();
    vi.clearAllMocks();
  });

  it('stops the run without retry by default; retry starts from the backend defaults', async () => {
    const { root, onApply } = setup(llm());
    await flush();
    expect(findByText('出错时', 'h3', root)).toBeDefined();
    expect(checkedRadio(root)).toBe('终止运行');
    expect(inputOf('次数')).toBeNull();
    root.querySelector<HTMLElement>('.el-switch')?.click();
    expect(lastCall(onApply)).toEqual(
      op('llm', [], { on_error: 'terminate', retry: { max_retries: 2, interval_ms: 1000 } }),
    );
  });

  it('edits the retry times and interval within their bounds', async () => {
    const policy: ErrorPolicy = {
      on_error: 'terminate',
      retry: { max_retries: 2, interval_ms: 1000 },
    };
    const { root, onApply } = setup(llm(policy));
    await flush();
    expect(root.querySelector('.el-switch.is-checked')).not.toBeNull();
    expect(inputOf('次数')?.getAttribute('aria-valuemax')).toBe('3');
    expect(inputOf('次数')?.getAttribute('aria-valuemin')).toBe('1');
    expect(inputOf('间隔（毫秒）')?.getAttribute('aria-valuemin')).toBe('100');
    expect(inputOf('间隔（毫秒）')?.getAttribute('aria-valuemax')).toBe('5000');
    changeNumber('次数', '3');
    expect(lastCall(onApply)).toEqual(op('llm', ['retry', 'max_retries'], 3));
    changeNumber('间隔（毫秒）', '200');
    expect(lastCall(onApply)).toEqual(op('llm', ['retry', 'interval_ms'], 200));
    // 关掉重试：终止运行又不重试，不写错误策略
    root.querySelector<HTMLElement>('.el-switch')?.click();
    expect(lastCall(onApply)).toEqual(op('llm', [], null));
  });

  it('switches the handling as one op; leaving defaults drops them', async () => {
    const { onApply } = setup(llm());
    await flush();
    radio('输出默认值')?.click();
    expect(lastCall(onApply)).toEqual(op('llm', [], { on_error: 'default', default_output: {} }));
    radio('走失败分支')?.click();
    expect(lastCall(onApply)).toEqual(op('llm', [], { on_error: 'fail_branch' }));
    unmountAll();

    const filled = setup(llm({ on_error: 'default', default_output: { text: '稍后再试' } }));
    await flush();
    radio('终止运行')?.click();
    expect(lastCall(filled.onApply)).toEqual(op('llm', [], null));
  });

  it('lists one constant per output by type, blank meaning null', async () => {
    const policy: ErrorPolicy = {
      on_error: 'default',
      default_output: { text: '稍后再试', old: 1 },
    };
    const { root, onApply } = setup(llm(policy));
    await flush();
    const labels = [...root.querySelectorAll('.error-default-row')].map(
      (row) => row.closest('.el-form-item')?.querySelector('.el-form-item__label')?.textContent,
    );
    expect(labels).toEqual(['text', 'score', 'tags', 'meta', 'old']);
    expect(inputOf('text')?.value).toBe('稍后再试');

    typeInto(inputOf('text')!, '');
    expect(lastCall(onApply)).toEqual(op('llm', ['default_output', 'text'], undefined));
    changeNumber('score', '0.5');
    expect(lastCall(onApply)).toEqual(op('llm', ['default_output', 'score'], 0.5));
    // 输出里已经没有的旧键只能删
    const old = fieldOf('llm', '/error_policy/default_output/old');
    old?.querySelector<HTMLButtonElement>('button[aria-label="删除"]')?.click();
    expect(lastCall(onApply)).toEqual(op('llm', ['default_output', 'old'], undefined));
  });

  it('objects are written as JSON and checked before they are sent', async () => {
    const { onApply } = setup(llm({ on_error: 'default', default_output: {} }));
    await flush();
    const meta = fieldOf('llm', '/error_policy/default_output/meta');
    const area = meta?.querySelector<HTMLTextAreaElement>('textarea');
    typeInto(area!, '{a: 1}');
    area?.dispatchEvent(new Event('change', { bubbles: true }));
    await vi.waitFor(() => {
      expect(fieldError('llm', '/error_policy/default_output/meta')).toBe('不是合法的 JSON');
    });
    expect(onApply).not.toHaveBeenCalled();

    typeInto(area!, '[1]');
    area?.dispatchEvent(new Event('change', { bubbles: true }));
    await vi.waitFor(() => {
      expect(fieldError('llm', '/error_policy/default_output/meta')).toBe('类型和输出不一致');
    });

    typeInto(area!, '{"reason": "timeout"}');
    area?.dispatchEvent(new Event('change', { bubbles: true }));
    expect(lastCall(onApply)).toEqual(op('llm', ['default_output', 'meta'], { reason: 'timeout' }));
  });

  it('a question classifier picks its default class from the classes', async () => {
    const { onApply } = setup(classifier());
    await flush();
    radio('输出默认值')?.click();
    expect(lastCall(onApply)).toEqual(
      op('qc', [], { on_error: 'default', default_output: { class_id: 'c_refund' } }),
    );
    unmountAll();

    const shown = setup(
      classifier({ on_error: 'default', default_output: { class_id: 'c_refund' } }),
    );
    await flush();
    await choose('class_id', '其他');
    expect(lastCall(shown.onApply)).toEqual(op('qc', ['default_output', 'class_id'], 'c_other'));
  });

  it('shows issues under their fields', async () => {
    const issue = (path: string): Issue => ({
      code: 'FIELD_INVALID',
      level: 'error',
      message: 'x',
      node_id: 'llm',
      path,
    });
    const policy: ErrorPolicy = {
      on_error: 'default',
      retry: { max_retries: 2, interval_ms: 50 },
      default_output: { score: 'x' },
    };
    setup(llm(policy), {
      issues: [
        issue('/error_policy/retry/interval_ms'),
        issue('/error_policy/default_output/score'),
      ],
    });
    await vi.waitFor(() => {
      expect(fieldError('llm', '/error_policy/retry/interval_ms')).not.toBe('');
    });
    expect(fieldError('llm', '/error_policy/default_output/score')).not.toBe('');
  });

  it('is read-only when disabled', async () => {
    const { root, onApply } = setup(llm({ on_error: 'default', default_output: {} }), {
      disabled: true,
    });
    await flush();
    expect(allDisabled(root)).toBe(true);
    radio('走失败分支')?.click();
    root.querySelector<HTMLElement>('.el-switch')?.click();
    expect(onApply).not.toHaveBeenCalled();
  });
});
