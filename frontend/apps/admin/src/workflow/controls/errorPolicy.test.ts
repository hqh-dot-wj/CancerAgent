import { describe, expect, it } from 'vitest';
import openapiText from '../../../../../../docs/api/openapi.json?raw';
import { applyOp, opField } from '../dsl/graph';
import type { AnyNode, Graph, NodeOf } from '../dsl/types';
import { createHistory } from '../editor/history';
import {
  defaultFields,
  defaultText,
  errorPolicyOp,
  fitsType,
  initialDefaults,
  parseDefault,
  RETRY_INTERVAL,
  RETRY_TIMES,
  samePolicy,
  withOnError,
  withRetry,
} from './errorPolicy';

const RETRY = { max_retries: 2, interval_ms: 1000 };

interface Property {
  maximum?: number;
  default?: unknown;
}

/** 上限、默认值对照导出的接口契约（同 bounds.test.ts）：后端改了，这里先红 */
const retrySchema = (
  JSON.parse(openapiText) as {
    components: { schemas: Record<string, { properties: Record<string, Property> }> };
  }
).components.schemas.RetryPolicy?.properties;

function graphWith(node: AnyNode): Graph {
  return {
    dsl_version: 1,
    kind: 'task',
    conversation_variables: [],
    nodes: [
      { id: 'start', type: 'start', title: '', config: { inputs: [] } },
      node,
      { id: 'end', type: 'end', title: '', config: { outputs: [] } },
      { id: 'fallback', type: 'template', title: '' },
    ],
    edges: [
      { source: 'start', source_handle: 'out', target: 'llm' },
      { source: 'llm', source_handle: 'out', target: 'end' },
      { source: 'llm', source_handle: 'error', target: 'fallback' },
    ],
    layout: {},
  };
}

describe('error policy rules', () => {
  it('retry bounds match the DSL schema', () => {
    expect([RETRY_TIMES.max, RETRY_TIMES.fallback]).toEqual([
      retrySchema?.max_retries?.maximum,
      retrySchema?.max_retries?.default,
    ]);
    expect([RETRY_INTERVAL.max, RETRY_INTERVAL.fallback]).toEqual([
      retrySchema?.interval_ms?.maximum,
      retrySchema?.interval_ms?.default,
    ]);
  });

  it('terminate without retry is the default and is not written', () => {
    expect(withRetry(null, true)).toEqual({ on_error: 'terminate', retry: RETRY });
    expect(withRetry({ on_error: 'terminate', retry: RETRY }, false)).toBeNull();
    expect(withOnError({ on_error: 'fail_branch' }, 'terminate', {})).toBeNull();
  });

  it('keeps the retry settings when the handling changes', () => {
    const retried = { on_error: 'terminate' as const, retry: { max_retries: 3, interval_ms: 200 } };
    expect(withOnError(retried, 'fail_branch', {})).toEqual({
      on_error: 'fail_branch',
      retry: { max_retries: 3, interval_ms: 200 },
    });
    expect(withRetry({ on_error: 'fail_branch' }, true)).toEqual({
      on_error: 'fail_branch',
      retry: RETRY,
    });
  });

  it('default values are kept while on default and dropped when leaving it', () => {
    const policy = withOnError(null, 'default', { class_id: 'c1' });
    expect(policy).toEqual({ on_error: 'default', default_output: { class_id: 'c1' } });
    const filled = { on_error: 'default' as const, default_output: { text: '稍后再试' } };
    expect(withRetry(filled, true)).toEqual({ ...filled, retry: RETRY });
    expect(withOnError(filled, 'default', {})).toEqual(filled);
    expect(withOnError(filled, 'fail_branch', {})).toEqual({ on_error: 'fail_branch' });
  });

  it('a question classifier starts with its first class', () => {
    const classifier: NodeOf<'question_classifier'> = {
      id: 'qc',
      type: 'question_classifier',
      title: '',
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
    expect(initialDefaults(classifier)).toEqual({ class_id: 'c_refund' });
    expect(initialDefaults({ id: 'llm', type: 'llm', title: '' })).toEqual({});
  });

  it('lists the outputs except files, then stale keys', () => {
    const outputs = [
      { name: 'text', type: 'string' as const },
      { name: 'files', type: 'array[file]' as const },
      { name: 'json', type: 'object' as const },
    ];
    expect(defaultFields(outputs, { old: 1, text: 'a' })).toEqual([
      { name: 'text', type: 'string', extra: false },
      { name: 'json', type: 'object', extra: false },
      { name: 'old', type: null, extra: true },
    ]);
  });

  it('parses JSON defaults and checks them against the output type', () => {
    expect(parseDefault('', 'object')).toEqual({ ok: true, value: undefined });
    expect(parseDefault('{"a":1}', 'object')).toEqual({ ok: true, value: { a: 1 } });
    expect(parseDefault('{a:1}', 'object')).toEqual({ ok: false, reason: 'invalidJson' });
    expect(parseDefault('[1, "2"]', 'array[number]')).toEqual({
      ok: false,
      reason: 'typeMismatch',
    });
    expect(parseDefault('[{"a":1}]', 'array[object]')).toEqual({ ok: true, value: [{ a: 1 }] });
    expect(fitsType([true], 'array[boolean]')).toBe(true);
    expect(fitsType('x', null)).toBe(true);
    expect(fitsType(1, 'string')).toBe(false);
    expect(defaultText(null)).toBe('');
    expect(defaultText({ a: 1 })).toBe('{\n  "a": 1\n}');
  });

  it('compares policies as JSON', () => {
    expect(samePolicy(null, undefined)).toBe(true);
    expect(samePolicy({ on_error: 'fail_branch' }, { on_error: 'fail_branch' })).toBe(true);
    expect(samePolicy({ on_error: 'fail_branch' }, null)).toBe(false);
  });
});

describe('node.errorPolicy op', () => {
  const llm: AnyNode = {
    id: 'llm',
    type: 'llm',
    title: '',
    error_policy: { on_error: 'fail_branch' },
  };

  it('leaving the failure branch drops the error edges in the same op', () => {
    const graph = graphWith(llm);
    const next = applyOp(graph, errorPolicyOp('llm', [], null));
    expect(next.nodes?.find((node) => node.id === 'llm')?.error_policy).toBeNull();
    expect(next.edges).toEqual([
      { source: 'start', source_handle: 'out', target: 'llm' },
      { source: 'llm', source_handle: 'out', target: 'end' },
    ]);
    // 改之前的图原样留着：撤销换回它，策略和线一起回来
    expect(graph.edges).toHaveLength(3);
    const history = createHistory();
    const field = opField(errorPolicyOp('llm', [], null));
    history.record(graph, { merge: null, fields: field ? [field.path] : [] }, 0);
    expect(history.undo(next)?.graph).toBe(graph);
  });

  it('keeps the error edges while on the failure branch and edits one cell', () => {
    const graph = graphWith({ ...llm, error_policy: { on_error: 'fail_branch', retry: RETRY } });
    const next = applyOp(graph, errorPolicyOp('llm', ['retry', 'max_retries'], 3));
    expect(next.nodes?.find((node) => node.id === 'llm')?.error_policy).toEqual({
      on_error: 'fail_branch',
      retry: { max_retries: 3, interval_ms: 1000 },
    });
    expect(next.edges).toHaveLength(3);
    expect(applyOp(next, errorPolicyOp('llm', ['retry', 'max_retries'], 3))).toBe(next);
    expect(opField(errorPolicyOp('llm', ['retry', 'max_retries'], 3))).toEqual({
      nodeId: 'llm',
      path: '/error_policy/retry/max_retries',
    });
  });

  it('removes one default value with undefined', () => {
    const policy = { on_error: 'default' as const, default_output: { text: 'a', json: {} } };
    const graph = graphWith({ ...llm, error_policy: policy });
    const next = applyOp(graph, errorPolicyOp('llm', ['default_output', 'text'], undefined));
    expect(next.nodes?.find((node) => node.id === 'llm')?.error_policy).toEqual({
      on_error: 'default',
      default_output: { json: {} },
    });
    // 不走失败分支了：error 出口的线不留
    expect(next.edges).toHaveLength(2);
  });
});
