import { afterEach, describe, expect, it } from 'vitest';
import openapiText from '../../../../../../../docs/api/openapi.json?raw';
import { flush, unmountAll } from '@/testing';
import { FIELD_NAME_MAX_LENGTH } from '@/workflow/controls/fieldDecl';
import { mountNode } from '@/workflow/controls/nodeTesting';
import type { NodeOf } from '@/workflow/dsl/types';
import { codeSpec } from '.';
import {
  CODE_INPUTS_MAX,
  CODE_MAX_LENGTH,
  CODE_OUTPUT_TYPES,
  CODE_OUTPUTS_MAX,
  CODE_RESERVED_OUTPUTS,
  CODE_TIMEOUT_DEFAULT_MS,
  CODE_TIMEOUT_MAX_MS,
  CODE_TIMEOUT_MIN_MS,
  type CodeConfig,
  DEFAULT_CODE,
  languageLabelKey,
  newCodeInput,
  newCodeOutput,
  numberedName,
  PYTHON_KEYWORDS,
  timeoutMsOf,
  timeoutSeconds,
} from './code';
import CodeCard from './CodeCard.vue';

// 出口、输出、默认配置和后端的对照在 dsl/fixtures.test.ts（共用样例）；面板在 CodePanel.test.ts

interface SchemaNode {
  maxLength?: number;
  maxItems?: number;
  maximum?: number;
  minimum?: number;
  default?: unknown;
  properties?: Record<string, SchemaNode>;
}
const schemas = (JSON.parse(openapiText) as { components: { schemas: Record<string, SchemaNode> } })
  .components.schemas;

/** OpenAPI 里某个 schema 的一个属性；没有时为空对象 */
function prop(schema: string, name: string): SchemaNode {
  return schemas[schema]?.properties?.[name] ?? {};
}

function codeNode(config: Partial<CodeConfig> = {}): NodeOf<'code'> {
  return {
    id: 'code_1',
    type: 'code',
    title: '',
    config: { ...codeSpec.defaultConfig({ kind: 'task' }), ...config },
  };
}

describe('code node rules', () => {
  afterEach(() => {
    unmountAll();
  });

  it('bounds match the DSL schema', () => {
    expect(prop('CodeConfig', 'inputs').maxItems).toBe(CODE_INPUTS_MAX);
    expect(prop('CodeConfig', 'outputs').maxItems).toBe(CODE_OUTPUTS_MAX);
    const timeout = prop('CodeConfig', 'timeout_ms');
    expect([timeout.minimum, timeout.maximum, timeout.default]).toEqual([
      CODE_TIMEOUT_MIN_MS,
      CODE_TIMEOUT_MAX_MS,
      CODE_TIMEOUT_DEFAULT_MS,
    ]);
    expect(prop('CodeConfig', 'code').default).toBe(DEFAULT_CODE);
    expect(schemas.CodeSource?.maxLength).toBe(CODE_MAX_LENGTH);
    expect(prop('CodeInput', 'name').maxLength).toBe(FIELD_NAME_MAX_LENGTH);
    expect(prop('CodeOutput', 'name').maxLength).toBe(FIELD_NAME_MAX_LENGTH);
  });

  it('keeps file types out of the outputs and reserves the failure outputs', () => {
    expect(CODE_OUTPUT_TYPES).toEqual([
      'string',
      'number',
      'boolean',
      'object',
      'array[string]',
      'array[number]',
      'array[boolean]',
      'array[object]',
    ]);
    expect(CODE_RESERVED_OUTPUTS).toEqual(['error_code', 'error_message']);
  });

  it('reserves the Python keywords that a lowercase name can spell', () => {
    expect(PYTHON_KEYWORDS).toHaveLength(32);
    expect(PYTHON_KEYWORDS).toEqual(expect.arrayContaining(['class', 'def', 'lambda', 'yield']));
    // 软关键字能当参数名；True、False、None 进不了名字的掩码
    for (const name of ['match', 'case', 'type', '_', 'true', 'none']) {
      expect(PYTHON_KEYWORDS).not.toContain(name);
    }
  });

  it('names new rows after the ones already taken', () => {
    expect(newCodeInput([{ name: 'arg1', value: null }])).toEqual({ name: 'arg2', value: null });
    expect(newCodeOutput([{ name: 'result', type: 'string' }])).toEqual({
      name: 'result1',
      type: 'string',
    });
    expect(numberedName('arg', [{ name: 'arg1' }, { name: 'arg2' }, { name: 'arg4' }])).toBe(
      'arg3',
    );
    expect(numberedName('arg', [])).toBe('arg1');
  });

  it('shows the timeout in seconds and stores it in milliseconds', () => {
    expect(timeoutSeconds(CODE_TIMEOUT_DEFAULT_MS)).toBe(30);
    expect(timeoutSeconds(1500)).toBe(1.5);
    expect(timeoutSeconds(undefined)).toBe(30);
    expect(timeoutMsOf(45)).toBe(45000);
    expect(timeoutMsOf(2.0004)).toBe(2000);
    expect(timeoutMsOf(null)).toBe(CODE_TIMEOUT_DEFAULT_MS);
    expect(timeoutMsOf(Number.NaN)).toBe(CODE_TIMEOUT_DEFAULT_MS);
  });

  it('names the language, and leaves an unknown one as it is', () => {
    expect(languageLabelKey('python3')).toBe('agentNodes.code.languages.python3');
    expect(languageLabelKey('ruby')).toBeNull();
  });

  it('card shows the language and the declared output names', async () => {
    const node = codeNode({
      outputs: [
        { name: 'items', type: 'array[object]' },
        { name: '', type: 'number' },
        { name: 'ok', type: 'boolean' },
      ],
    });
    const { root } = mountNode(CodeCard, { node, kind: 'task' });
    await flush();
    expect(root.querySelector('.code-card__language')?.textContent).toBe('Python');
    const tags = [...root.querySelectorAll('.summary-tags__tag')].map((tag) => tag.textContent);
    expect(tags.map((tag) => tag?.trim())).toEqual(['items', 'ok']);
  });

  it('card has no tags when nothing is declared', async () => {
    const { root } = mountNode(CodeCard, { node: codeNode({ outputs: [] }), kind: 'chat' });
    await flush();
    expect(root.querySelector('.code-card__language')?.textContent).toBe('Python');
    expect(root.querySelector('.summary-tags')).toBeNull();
  });
});
