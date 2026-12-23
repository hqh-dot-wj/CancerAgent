import { recordOf } from '../detailJson';

/**
 * 等确认的脚本要拿到什么（store-v1.md 10.4）：参数是 {args: 命令行参数, files: {路径: 内容}}，两项都可以没有。
 */

export interface ScriptFile {
  readonly path: string;
  readonly text: string;
  /** 按 UTF-8 写进工作区的字节数 */
  readonly size: number;
}

export interface ScriptRequest {
  readonly args: readonly string[];
  readonly files: readonly ScriptFile[];
}

const KNOWN_KEYS: ReadonlySet<string> = new Set(['args', 'files']);

function argsOf(value: unknown): readonly string[] | null {
  const args: unknown = value ?? [];
  return Array.isArray(args) && args.every((item) => typeof item === 'string') ? args : null;
}

function isTextMap(value: unknown): value is Record<string, string> {
  const record = recordOf(value);
  return record !== null && Object.values(record).every((text) => typeof text === 'string');
}

function filesOf(value: unknown): readonly ScriptFile[] | null {
  const files: unknown = value ?? {};
  if (!isTextMap(files)) {
    return null;
  }
  const encoder = new TextEncoder();
  return Object.entries(files).map(([path, text]) => ({
    path,
    text,
    size: encoder.encode(text).length,
  }));
}

/**
 * 认不出来时为 null：有别的项，或者类型对不上。这时要把参数整个原样列出来，确认的人不能少看到东西
 */
export function scriptRequestOf(value: Readonly<Record<string, unknown>>): ScriptRequest | null {
  const args = argsOf(value.args);
  const files = filesOf(value.files);
  const known = Object.keys(value).every((key) => KNOWN_KEYS.has(key));
  return known && args && files ? { args, files } : null;
}
