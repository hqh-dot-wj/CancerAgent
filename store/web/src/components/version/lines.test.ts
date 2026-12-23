import { describe, expect, it } from 'vitest';
import type { DiffLine } from '@/api/types';
import { diffRows, numberLines, onlyLineEndings } from './lines';

describe('numberLines', () => {
  it.each([
    ['空文件没有行号', '', 0, ''],
    ['结尾没有换行', 'a\nb', 2, '1\n2'],
    ['结尾的换行不多算一行', 'a\nb\n', 2, '1\n2'],
    ['空行也算一行', '\n\n', 2, '1\n2'],
  ])('%s', (_, text, count, numbers) => {
    expect(numberLines(text)).toEqual({ count, numbers });
  });
});

function line(
  kind: DiffLine['kind'],
  old: number | null,
  next: number | null,
  text = '',
): DiffLine {
  return { kind, old_line: old, new_line: next, text };
}

describe('diffRows', () => {
  it('行号接不上的地方前面是省略的行；从第一行开始的不算省略', () => {
    const rows = diffRows([
      line('context', 1, 1),
      line('removed', 2, null),
      line('added', null, 2),
      line('context', 3, 3),
      line('context', 20, 20),
      line('added', null, 21),
    ]);
    expect(rows.map((row) => row.gap)).toEqual([false, false, false, false, true, false]);
  });

  it('第一段改动不在开头时，前面也有省略', () => {
    expect(diffRows([line('context', 8, 8)])[0]?.gap).toBe(true);
  });

  it('整个文件是新增的：旧行号一直为空，中间没有省略', () => {
    const rows = diffRows([line('added', null, 1), line('added', null, 2)]);
    expect(rows.some((row) => row.gap)).toBe(false);
  });
});

describe('onlyLineEndings', () => {
  it('去掉的和加上的是同样的几行：只改了换行符', () => {
    const lines = [
      line('context', 1, 1, '没变'),
      line('removed', 2, null, 'a'),
      line('removed', 3, null, ''),
      line('added', null, 2, 'a'),
      line('added', null, 3, ''),
      line('context', 4, 4, '没变'),
      line('removed', 9, null, 'b'),
      line('added', null, 9, 'b'),
    ];
    expect(onlyLineEndings(lines)).toBe(true);
  });

  it('挨着的几行文字一样，后端可能拿前一行当成没变的：也是只改了换行符', () => {
    const lines = [line('removed', 1, null), line('context', 2, 1), line('added', null, 2)];
    expect(onlyLineEndings(lines)).toBe(true);
  });

  it.each([
    ['没有改动', []],
    ['文字不同', [line('removed', 1, null, 'a'), line('added', null, 1, 'b')]],
    ['只多了一行', [line('added', null, 1, 'a')]],
    [
      '还有一行真的改了',
      [
        line('removed', 1, null, 'a'),
        line('removed', 2, null, 'b'),
        line('added', null, 1, 'a'),
        line('added', null, 2, 'c'),
      ],
    ],
    [
      '同一行挪了位置，文字也一样',
      [
        line('removed', 1, null, 'return'),
        line('context', 2, 1, 'check()'),
        line('added', null, 2, 'return'),
      ],
    ],
  ])('%s不算', (_, lines) => {
    expect(onlyLineEndings(lines)).toBe(false);
  });
});
