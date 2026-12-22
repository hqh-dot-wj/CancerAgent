import { describe, expect, it } from 'vitest';
import {
  OUTPUT_KEY_MAX_LENGTH,
  outputFieldsOf,
  outputName,
  sameOutputFields,
  TOOL_OUTPUT_FIELDS_MAX,
  type ToolOutputField,
  varTypeOf,
} from './outputFields';

/**
 * 共用样例 docs/api/dsl-fixtures/tool-output-fields.json：后端 tool_outputs.py 跑同一组，期望是手算的。
 * 用 import.meta.glob 读（同 workflow/dsl/fixtures.test.ts）：jsdom 里 import.meta.url 拼不出磁盘路径。
 * 最多 64 个字段、原名超过 128 位跳过，两条由两边各自的单元测试覆盖（下面的第二组）。
 */

const FIXTURES = import.meta.glob(
  '../../../../../../../docs/api/dsl-fixtures/tool-output-fields.json',
  { eager: true, import: 'default' },
);

interface OutputCase {
  name: string;
  output_schema: unknown;
  fields: ToolOutputField[];
}

function fixtureCases(): OutputCase[] {
  const [loaded] = Object.values(FIXTURES) as { cases: OutputCase[] }[];
  if (!loaded) {
    throw new Error('共用样例里没有 tool-output-fields.json');
  }
  return loaded.cases;
}

describe('tool output fields: shared fixtures', () => {
  const cases = fixtureCases();

  it('reads every case', () => {
    expect(cases.length).toBeGreaterThan(0);
  });

  it.each(cases.map((item) => [item.name, item] as const))('%s', (_, item) => {
    expect(outputFieldsOf(item.output_schema)).toEqual(item.fields);
  });
});

describe('tool output fields: limits', () => {
  it('keeps at most 64 fields, skipped ones do not count', () => {
    const properties: Record<string, unknown> = { 日期: { type: 'string' } };
    for (let index = 0; index < TOOL_OUTPUT_FIELDS_MAX + 6; index += 1) {
      properties[`field${index}`] = { type: 'string' };
    }
    const fields = outputFieldsOf({ type: 'object', properties });

    expect(fields).toHaveLength(TOOL_OUTPUT_FIELDS_MAX);
    expect(fields[0]).toEqual({ name: 'field0', key: 'field0', type: 'string' });
    expect(fields.at(-1)?.key).toBe(`field${TOOL_OUTPUT_FIELDS_MAX - 1}`);
  });

  it('skips keys longer than 128 code points and names longer than 64', () => {
    const fits = 'a'.repeat(64);
    expect(outputName(fits)).toBe(fits);
    expect(outputName('a'.repeat(65))).toBeNull();
    // 原名 128 位以内、去掉下划线后能用的照样算；超过 128 位的不看转出来的名字
    const padded = `${'_'.repeat(OUTPUT_KEY_MAX_LENGTH - 1)}a`;
    expect(outputName(padded)).toBe('a');
    expect(outputName(`_${padded}`)).toBeNull();
    // 按码位数：一个表情是两个 UTF-16 单元，只算一位
    const emoji = `${'😀'.repeat(OUTPUT_KEY_MAX_LENGTH - 1)}a`;
    expect(outputName(emoji)).toBe('a');
  });

  it('types: nullable unions count, nested arrays and unknown types do not', () => {
    expect(varTypeOf({ type: ['string', 'null'] })).toBe('string');
    expect(varTypeOf({ type: ['string', 'number'] })).toBeNull();
    expect(varTypeOf({ type: 'array', items: { type: 'array', items: { type: 'string' } } })).toBe(
      null,
    );
    expect(varTypeOf({ type: 'constructor' })).toBeNull();
    expect(varTypeOf({ $ref: '#/defs/a' })).toBeNull();
    expect(varTypeOf('string')).toBeNull();
  });

  it('compares stored fields with the computed ones', () => {
    const fields = outputFieldsOf({ properties: { orderId: { type: 'integer' } } });
    expect(sameOutputFields(fields, [{ name: 'order_id', key: 'orderId', type: 'number' }])).toBe(
      true,
    );
    expect(sameOutputFields(fields, [{ name: 'order_id', key: 'orderId', type: 'string' }])).toBe(
      false,
    );
    expect(sameOutputFields(fields, [])).toBe(false);
  });
});
