import { numberOf, recordOf } from './detailJson';

/**
 * 技能产出的文件（store-v1.md 10.5）：在节点的输出、运行的结果里是一个对象 {id, name, mime_type, size}。
 * 步骤详情的输出和任务型的结果把它显示成可以下载的文件，别的地方（变量面板等）照旧是 JSON。
 */
export interface RunFile {
  readonly id: string;
  readonly name: string;
  readonly mime_type: string;
  /** 字节 */
  readonly size: number;
}

/** 值是文件的那几项输出 */
export interface FileOutput {
  /** 输出名 */
  readonly name: string;
  readonly files: readonly RunFile[];
}

const FILE_ID_PREFIX = 'rf_';
const HTTP_PROTOCOLS: ReadonlySet<string> = new Set(['http:', 'https:']);

export function isRunFile(value: unknown): value is RunFile {
  const file = recordOf(value);
  return (
    typeof file?.id === 'string' &&
    file.id.startsWith(FILE_ID_PREFIX) &&
    typeof file.name === 'string' &&
    typeof file.mime_type === 'string' &&
    typeof file.size === 'number'
  );
}

/** 一个文件，或者不空的一组文件；别的值为 null */
export function runFilesOf(value: unknown): readonly RunFile[] | null {
  if (isRunFile(value)) {
    return [value];
  }
  return Array.isArray(value) && value.length > 0 && value.every(isRunFile) ? value : null;
}

/** 输出（输出名 → 值）里是文件的那几项 */
export function fileOutputsOf(outputs: unknown): FileOutput[] {
  return Object.entries(recordOf(outputs) ?? {}).flatMap(([name, value]) => {
    const files = runFilesOf(value);
    return files ? [{ name, files }] : [];
  });
}

/** 列成文件的几项去掉以后，还要按 JSON 显示的输出；一项都不剩时为 null */
export function outputsWithout(outputs: unknown, shown: readonly FileOutput[]): unknown {
  const record = recordOf(outputs);
  if (!record || shown.length === 0) {
    return outputs;
  }
  const names = new Set(shown.map((item) => item.name));
  const rest = Object.entries(record).filter(([name]) => !names.has(name));
  return rest.length > 0 ? Object.fromEntries(rest) : null;
}

/** 没有保存的文件数（detail.files_skipped）：超过个数上限才有这个键 */
export function skippedFilesOf(detail: unknown): number {
  return numberOf(recordOf(detail)?.files_skipped) ?? 0;
}

/** 下载地址打开前先看是不是网址，免得把 javascript: 之类的交给浏览器 */
export function isHttpUrl(url: string): boolean {
  try {
    return HTTP_PROTOCOLS.has(new URL(url).protocol);
  } catch {
    return false;
  }
}
