import type { FunctionTestOut, SchemaIssueOut } from '@/api/toolFunctions';
import type { CodeMark } from '@/components/code/issueMarks';
import type { StatusTone } from '@/components/common/types';
import { isJsonObject, jsonText, splitPointer } from './functionForm';

/**
 * 试运行（docs/design/executor-v1.md 10.6）的纯函数：参数的初值、接口 issues 分到参数编辑器上、结果的颜色。
 */

/** 按类型给的空值；array、object 每次取新的 */
const BLANKS: ReadonlyMap<string, () => unknown> = new Map<string, () => unknown>([
  ['string', () => ''],
  ['integer', () => 0],
  ['number', () => 0],
  ['boolean', () => false],
  ['array', () => []],
  ['object', () => ({})],
]);

export const TEST_STATUS_TONES: Readonly<Record<FunctionTestOut['status'], StatusTone>> = {
  succeeded: 'success',
  failed: 'danger',
  timeout: 'warning',
};

function requiredOf(schema: Record<string, unknown>): Set<string> {
  const listed = Array.isArray(schema.required) ? schema.required : [];
  return new Set(listed.filter((name): name is string => typeof name === 'string'));
}

/** 必填又没有默认值的：依次取第一个枚举值、嵌套对象的初值、按类型的空值 */
function requiredSample(spec: Record<string, unknown>): unknown {
  if (Array.isArray(spec.enum) && spec.enum.length > 0) {
    return spec.enum[0];
  }
  if (spec.type === 'object' && isJsonObject(spec.properties)) {
    return sampleObject(spec);
  }
  const blank = typeof spec.type === 'string' ? BLANKS.get(spec.type) : undefined;
  return blank ? blank() : null;
}

/** 一个属性的初值：有默认值用默认值，可选的不给（undefined） */
function sampleOf(spec: unknown, required: boolean): unknown {
  if (!isJsonObject(spec)) {
    return required ? null : undefined;
  }
  if ('default' in spec) {
    return spec.default;
  }
  return required ? requiredSample(spec) : undefined;
}

function sampleObject(schema: Record<string, unknown>): Record<string, unknown> {
  const properties = isJsonObject(schema.properties) ? schema.properties : {};
  const required = requiredOf(schema);
  const out: Record<string, unknown> = {};
  for (const [name, spec] of Object.entries(properties)) {
    const value = sampleOf(spec, required.has(name));
    if (value !== undefined) {
      out[name] = value;
    }
  }
  return out;
}

/** 参数编辑器的初值（JSON 原文）：必填的属性都给出值，可选的只放有默认值的 */
export function initialArguments(schema: unknown): string {
  return jsonText(isJsonObject(schema) ? sampleObject(schema) : {});
}

/**
 * 试运行被拒时的 issues：/arguments/… 标在参数编辑器上（去掉 /arguments），
 * /config/…、/secrets/… 由配置项自己认领，其余的原样列出。
 */
export function argumentMarks(issues: readonly SchemaIssueOut[]): CodeMark[] {
  return issues.flatMap((issue) => {
    const { head, rest } = splitPointer(issue.path);
    return head === 'arguments' ? [{ pointer: rest, message: issue.message }] : [];
  });
}

/** 输出的 JSON 原文；没有输出时为空串 */
export function outputText(output: FunctionTestOut['output']): string {
  return output ? jsonText(output) : '';
}
