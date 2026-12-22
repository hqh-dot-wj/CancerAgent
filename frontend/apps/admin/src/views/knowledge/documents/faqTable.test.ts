import { describe, expect, it } from 'vitest';
import {
  appendRows,
  decodeCsv,
  detectDelimiter,
  faqDrafts,
  headerColumns,
  parseDelimited,
  splitSimilar,
} from './faqTable';

describe('parseDelimited', () => {
  it('splits rows and cells, with quoted cells holding delimiters, line breaks and quotes', () => {
    expect(parseDelimited('a\tb\r\nc\t"d\te"\n"多\n行"\t"说""好"""\n', '\t')).toEqual([
      ['a', 'b'],
      ['c', 'd\te'],
      ['多\n行', '说"好"'],
    ]);
    expect(parseDelimited('x,y\nz', ',')).toEqual([['x', 'y'], ['z']]);
    expect(parseDelimited('a,,\n', ',')).toEqual([['a', '', '']]);
    expect(parseDelimited('', ',')).toEqual([]);
  });

  it('keeps a quote inside an unquoted cell as it is', () => {
    expect(parseDelimited('5"屏,ok', ',')).toEqual([['5"屏', 'ok']]);
  });
});

describe('detectDelimiter', () => {
  it('prefers tabs, then semicolons when they outnumber commas', () => {
    expect(detectDelimiter('问题\t答案\n')).toBe('\t');
    expect(detectDelimiter('问题;答案;分类\n1,2')).toBe(';');
    expect(detectDelimiter('问题,答案')).toBe(',');
    expect(detectDelimiter('只有一列')).toBe(',');
  });
});

describe('headerColumns', () => {
  it('finds the columns by name in either language, in any order', () => {
    expect(headerColumns(['分类', ' 标准答案 ', '问题', 'Similar_Questions'])).toEqual({
      category: 0,
      answer: 1,
      question: 2,
      similar: 3,
    });
    expect(headerColumns(['Question', 'Answer'])).toEqual({ question: 0, answer: 1 });
  });

  it('is not a header without both question and answer', () => {
    expect(headerColumns(['问题', '分类'])).toBeUndefined();
    expect(headerColumns(['如何报销', '在系统里提交'])).toBeUndefined();
  });
});

describe('faqDrafts', () => {
  it('reads a pasted sheet with a header and skips blank rows', () => {
    const text = '问题\t答案\t相似问法\t分类\n如何报销\t走审批\t怎么报销|报销流程\t财务\n\t\t\t\n';
    expect(faqDrafts(text)).toEqual([
      {
        question: '如何报销',
        answer: '走审批',
        similar: ['怎么报销', '报销流程'],
        category: '财务',
      },
    ]);
  });

  it('uses the default column order without a header and keeps rows missing one side', () => {
    expect(faqDrafts('如何请假,找主管\n只有问题,')).toEqual([
      { question: '如何请假', answer: '找主管', similar: [], category: '' },
      { question: '只有问题', answer: '', similar: [], category: '' },
    ]);
  });

  it('trims every field to the backend limits', () => {
    const [draft] = faqDrafts(`${'问'.repeat(400)},${'答'.repeat(20)},,${'类'.repeat(200)}`);
    expect(draft?.question).toHaveLength(300);
    expect(draft?.category).toHaveLength(120);
  });
});

describe('splitSimilar', () => {
  it('splits on line breaks and bars, dropping blanks and repeats, at most 15', () => {
    expect(splitSimilar(' 甲 \n乙｜甲||丙 ')).toEqual(['甲', '乙', '丙']);
    const many = Array.from({ length: 20 }, (_, index) => `问${index}`).join('|');
    expect(splitSimilar(many)).toHaveLength(15);
  });
});

describe('decodeCsv', () => {
  it('reads UTF-8 without its BOM, and GB18030 from Chinese Excel', () => {
    const utf8 = new Uint8Array([0xef, 0xbb, 0xbf, ...new TextEncoder().encode('问题,答案')]);
    expect(decodeCsv(utf8.buffer)).toBe('问题,答案');
    // 「问题」的 GBK 编码
    const gbk = new Uint8Array([0xce, 0xca, 0xcc, 0xe2]);
    expect(decodeCsv(gbk.buffer)).toBe('问题');
  });
});

describe('appendRows', () => {
  it('drops blank rows, appends the new ones and caps the total', () => {
    const isBlank = (row: string) => row === '';
    expect(appendRows(['a', ''], ['b', 'c'], { isBlank, max: 5 })).toEqual({
      rows: ['a', 'b', 'c'],
      truncated: false,
    });
    expect(appendRows(['a'], ['b', 'c'], { isBlank, max: 2 })).toEqual({
      rows: ['a', 'b'],
      truncated: true,
    });
  });
});
