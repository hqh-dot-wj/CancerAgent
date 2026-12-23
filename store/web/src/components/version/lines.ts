import type { DiffLine } from '@/api/types';

/** 文件内容和差异的行号（docs/design/store-v1.md 4.7） */

export interface NumberedText {
  count: number;
  /** 每行一个行号，拼成一段文本 */
  numbers: string;
}

/** 文本的行号，结尾的换行不算新的一行。text 里的换行要先统一成 \n */
export function numberLines(text: string): NumberedText {
  if (text === '') {
    return { count: 0, numbers: '' };
  }
  const breaks = text.split('\n').length - 1;
  const count = text.endsWith('\n') ? breaks : breaks + 1;
  return { count, numbers: Array.from({ length: count }, (_, index) => index + 1).join('\n') };
}

/** 差异里的一行；gap 为真时它前面省略了没变的行 */
export interface DiffRow {
  line: DiffLine;
  gap: boolean;
}

/** 后端只给改动的行和上下几行，行号跳了的地方就是省略的 */
export function diffRows(lines: readonly DiffLine[]): DiffRow[] {
  let oldLine = 0;
  let newLine = 0;
  return lines.map((line) => {
    const oldSkipped = line.old_line !== null && line.old_line > oldLine + 1;
    const newSkipped = line.new_line !== null && line.new_line > newLine + 1;
    oldLine = line.old_line ?? oldLine;
    newLine = line.new_line ?? newLine;
    return { line, gap: oldSkipped || newSkipped };
  });
}

/** 差异里一边的内容，每行带着行号 */
function sideOf(lines: readonly DiffLine[], side: 'old_line' | 'new_line'): string[] {
  return lines.filter((line) => line[side] !== null).map((line) => `${line[side]} ${line.text}`);
}

/**
 * 是不是只改了换行符。差异里的文字不带换行符，这时两边每一行的文字都一样；行号也要一样，
 * 不然一行挪了位置也会被当成没改。
 */
export function onlyLineEndings(lines: readonly DiffLine[]): boolean {
  const before = sideOf(lines, 'old_line');
  const after = sideOf(lines, 'new_line');
  return (
    lines.length > 0 &&
    before.length === after.length &&
    before.every((line, index) => line === after[index])
  );
}
