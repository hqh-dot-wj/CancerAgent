import { VAR_TYPES } from '../../controls/labels';
import { FAILURE_OUTPUTS } from '../../dsl/derived';
import type { NodeConfigOf, VarType } from '../../dsl/types';

/**
 * 代码节点（executor-v1.md 第 9 节，后端 app/agent/dsl/nodes/code.py）的取值范围和就地规则：
 * - 代码最多 65536 个字符，由编辑器的事务过滤拦下；前端不检查语法；
 * - 输入、输出各 0–20 个；输出类型不含文件类（沙箱里没有平台的文件存储）；
 * - 输入名要当 main 的参数名用，不能是 Python 关键字；输出名不能是 error_code、error_message（失败分支占着）；
 * - 超时 1–300 秒，面板按秒填，存成毫秒，默认 30 秒。
 * 纯常量和纯函数，不依赖 Vue。
 */

export type CodeConfig = NodeConfigOf<'code'>;
export type CodeLanguage = CodeConfig['language'];
export type CodeInput = NonNullable<CodeConfig['inputs']>[number];
export type CodeOutput = NonNullable<CodeConfig['outputs']>[number];

/** 同后端 CODE_MAX_LENGTH、CODE_INPUTS_MAX、CODE_OUTPUTS_MAX */
export const CODE_MAX_LENGTH = 65536;
export const CODE_INPUTS_MAX = 20;
export const CODE_OUTPUTS_MAX = 20;

/** 同后端 CODE_TIMEOUT_DEFAULT_MS、CODE_TIMEOUT_MIN_MS、CODE_TIMEOUT_MAX_MS */
export const CODE_TIMEOUT_DEFAULT_MS = 30000;
export const CODE_TIMEOUT_MIN_MS = 1000;
export const CODE_TIMEOUT_MAX_MS = 300000;
const MS_PER_SECOND = 1000;
export const CODE_TIMEOUT_MIN_SECONDS = CODE_TIMEOUT_MIN_MS / MS_PER_SECOND;
export const CODE_TIMEOUT_MAX_SECONDS = CODE_TIMEOUT_MAX_MS / MS_PER_SECOND;
export const CODE_TIMEOUT_DEFAULT_SECONDS = CODE_TIMEOUT_DEFAULT_MS / MS_PER_SECOND;

/** 同后端 DEFAULT_CODE：一个输入 arg1，原样返回成 result */
export const DEFAULT_CODE = 'def main(arg1: str) -> dict:\n    return {"result": arg1}\n';
const DEFAULT_INPUT = 'arg1';
const DEFAULT_OUTPUT = 'result';
/** 新加的一行：arg2、result1……，接着默认的 arg1 往下编 */
const INPUT_PREFIX = 'arg';
const OUTPUT_PREFIX = 'result';
const DEFAULT_OUTPUT_TYPE: VarType = 'string';

/** 卡片上的语言名：文案键 agentNodes.code.languages.<language>；用 Record 写，加了语言这里编译不过 */
const LANGUAGE_LABELS: Readonly<Record<CodeLanguage, string>> = {
  python3: 'agentNodes.code.languages.python3',
};
const LANGUAGE_LABEL_KEYS: ReadonlyMap<string, string> = new Map(Object.entries(LANGUAGE_LABELS));

/**
 * Python 3.13 的关键字（keyword.kwlist）里小写的那些：名字的输入掩码只留小写字母、数字、下划线，
 * True、False、None 进不来。软关键字（match、case、type、_）能当参数名，不算。
 */
export const PYTHON_KEYWORDS: readonly string[] = [
  'and',
  'as',
  'assert',
  'async',
  'await',
  'break',
  'class',
  'continue',
  'def',
  'del',
  'elif',
  'else',
  'except',
  'finally',
  'for',
  'from',
  'global',
  'if',
  'import',
  'in',
  'is',
  'lambda',
  'nonlocal',
  'not',
  'or',
  'pass',
  'raise',
  'return',
  'try',
  'while',
  'with',
  'yield',
];

/** 输出名的保留名：选了失败分支时 error 一侧的两个输出 */
export const CODE_RESERVED_OUTPUTS: readonly string[] = FAILURE_OUTPUTS.map((item) => item.name);

const FILE_TYPES: ReadonlySet<VarType> = new Set<VarType>(['file', 'array[file]']);
/** 输出能用的类型：文件类的不行 */
export const CODE_OUTPUT_TYPES: readonly VarType[] = VAR_TYPES.filter(
  (type) => !FILE_TYPES.has(type),
);

/** 同共用样例 default-configs.json */
export function defaultCodeConfig(): CodeConfig {
  return {
    language: 'python3',
    code: DEFAULT_CODE,
    inputs: [{ name: DEFAULT_INPUT, value: null }],
    outputs: [{ name: DEFAULT_OUTPUT, type: DEFAULT_OUTPUT_TYPE }],
    timeout_ms: CODE_TIMEOUT_DEFAULT_MS,
  };
}

/** 语言名的文案键；不认识的语言（以后的版本建的）为 null，原样显示 */
export function languageLabelKey(language: string): string | null {
  return LANGUAGE_LABEL_KEYS.get(language) ?? null;
}

/** 没被用过的名字：prefix1、prefix2……（同默认的 arg1，不加下划线） */
export function numberedName(prefix: string, items: readonly { name: string }[]): string {
  const taken = new Set(items.map((item) => item.name));
  let index = 1;
  while (taken.has(`${prefix}${index}`)) {
    index += 1;
  }
  return `${prefix}${index}`;
}

/** 新的一个输入：没有取值，由发布校验报必填 */
export function newCodeInput(inputs: readonly CodeInput[]): CodeInput {
  return { name: numberedName(INPUT_PREFIX, inputs), value: null };
}

/** 新的一个输出：文本 */
export function newCodeOutput(outputs: readonly CodeOutput[]): CodeOutput {
  return { name: numberedName(OUTPUT_PREFIX, outputs), type: DEFAULT_OUTPUT_TYPE };
}

/** 存的毫秒 → 面板上的秒；不是整秒的照实显示（如 1.5） */
export function timeoutSeconds(ms: number | null | undefined): number {
  return (ms ?? CODE_TIMEOUT_DEFAULT_MS) / MS_PER_SECOND;
}

/** 面板上的秒 → 存的毫秒（整数）；清空时回到默认值 */
export function timeoutMsOf(seconds: number | null | undefined): number {
  return typeof seconds === 'number' && Number.isFinite(seconds)
    ? Math.round(seconds * MS_PER_SECOND)
    : CODE_TIMEOUT_DEFAULT_MS;
}
