import { describe, expect, it } from 'vitest';
import { hasInvisible, revealInvisible } from './invisible';

describe('hasInvisible（显示名用）', () => {
  it.each([
    ['零宽空格', 'a\u200Bb'],
    ['双向控制', 'a\u202Eb'],
    ['换行', 'a\nb'],
    ['行分隔符', 'a\u2028b'],
    ['私用区', 'a\uE000b'],
    ['单独的代理码位', 'a\uD800b'],
    ['韩文填充符', '\u3164'],
    ['半角的韩文填充符', 'a\uFFA0b'],
    ['韩文字母的填充符', '\u115F\u1160'],
    ['组合用的连接符', 'a\u034Fb'],
  ])('%s不能有', (_, value) => {
    expect(hasInvisible(value)).toBe(true);
  });

  it('普通的文字、空格、表情可以有', () => {
    expect(hasInvisible('示例 团队 Example-1 😀')).toBe(false);
  });
});

describe('revealInvisible（包里的内容用）', () => {
  it.each([
    ['双向控制', 'x = "a\u202Eb"', 'x = "a[U+202E]b"'],
    ['零宽空格', 'a\u200Bb', 'a[U+200B]b'],
    ['标签字符，超过四位', 'a\u{E0041}b', 'a[U+E0041]b'],
    ['韩文填充符：不算控制字符，但也看不见', 'a\u3164b', 'a[U+3164]b'],
    ['终端控制序列的开头', '\u001B[31m', '[U+001B][31m'],
  ])('%s换成记号', (_, text, shown) => {
    expect(revealInvisible(text)).toBe(shown);
  });

  it('普通的内容、制表、换行、表情后面的变体选择符不动', () => {
    const text = 'def f():\n\treturn "你好 ❤\uFE0F"\n';
    expect(revealInvisible(text)).toBe(text);
  });

  it.each([
    ['前面不是表情', 'a\uFE0Fb\uFE0E', 'a[U+FE0F]b[U+FE0E]'],
    ['同一个表情后面的第二个起', '😀\uFE0F\uFE0F\uFE0E', '😀\uFE0F[U+FE0F][U+FE0E]'],
    ['单独在开头', '\uFE0F说明', '[U+FE0F]说明'],
  ])('变体选择符只有紧跟表情的那一个有用，%s的标出来', (_, text, shown) => {
    expect(revealInvisible(text)).toBe(shown);
  });

  it('连着一长串变体选择符藏不住', () => {
    expect(revealInvisible(`说明${'\uFE0F\uFE0E'.repeat(50)}`)).toBe(
      `说明${'[U+FE0F][U+FE0E]'.repeat(50)}`,
    );
  });

  it.each([
    ['键帽', '1\uFE0F\u20E3 #\uFE0F\u20E3 *\uFE0F\u20E3'],
    ['拼出来的表情', '👩\u200D💻 👨\u200D👩\u200D👧 👩🏽\u200D🔬 👨\u200D🦰'],
    ['连字符前面带变体选择符', '❤\uFE0F\u200D🔥 🏳\uFE0F\u200D🌈 🏴\u200D☠\uFE0F'],
  ])('%s照常显示', (_, text) => {
    expect(revealInvisible(text)).toBe(text);
  });

  it.each([
    ['文字中间', 'a\u200Db', 'a[U+200D]b'],
    ['表情后面没有别的', '👩\u200D', '👩[U+200D]'],
    ['只有一边是表情', '👩\u200Da\u200D👩', '👩[U+200D]a[U+200D]👩'],
    ['连着几个', '👩\u200D\u200D💻', '👩[U+200D][U+200D]💻'],
  ])('连字符两边都是表情才有用，%s的标出来', (_, text, shown) => {
    expect(revealInvisible(text)).toBe(shown);
  });

  it('CRLF 当一个换行；单独的 CR 留下记号再换行，行号才和检查报告对得上', () => {
    expect(revealInvisible('a\r\nb')).toBe('a\nb');
    expect(revealInvisible('# 注释\rimport os')).toBe('# 注释[U+000D]\nimport os');
  });

  it('连着用几次结果一样（正则带 g，不能留下位置）', () => {
    expect([1, 2, 3].map(() => revealInvisible('\u200B'))).toEqual(Array(3).fill('[U+200B]'));
  });
});
