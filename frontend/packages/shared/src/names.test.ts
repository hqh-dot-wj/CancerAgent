import { describe, expect, it } from 'vitest';
import { nameIssue } from './index';

/** 与后端 tests/unit/test_iam_names.py 的 INVISIBLE、SLASHES 同一份清单 */
const INVISIBLE: Record<string, string> = {
  'U+200B': '\u200b',
  'U+202E': '\u202e',
  'U+2066': '\u2066',
  'U+FEFF': '\ufeff',
  'U+00AD': '\u00ad',
  'U+0009': '\t',
  'U+000A': '\n',
  'U+007F': '\x7f',
  'U+0085': '\x85',
  'U+2028': '\u2028',
  'U+2029': '\u2029',
  'U+E000': '\ue000',
  'U+D800': '\ud800',
};
const SLASHES = ['/', '\uff0f', '\u2044', '\u2215', '\u29f8', '\u2571'];

describe('nameIssue', () => {
  it.each([
    '  运营  ',
    '\u3000张三\u3000',
    'e\u0301',
    '研发 平台',
    '市场部（华东）：一组',
    'ＡＢＣ',
    'ｶﾀｶﾅ',
    '㍿',
    '😀 表情',
  ])('accepts %j', (name) => {
    expect(nameIssue(name)).toBeNull();
  });

  it.each(Object.keys(INVISIBLE))('rejects %s in the middle of a name', (codePoint) => {
    expect(nameIssue(`超级${INVISIBLE[codePoint]}管理员`)).toBe('invisible');
  });

  it('ignores whitespace that trimming removes, as the backend does', () => {
    expect(nameIssue('运营\n')).toBeNull();
    expect(nameIssue('\t运营 ')).toBeNull();
  });

  it('trims the edges the way Python str.strip() does, not String.prototype.trim', () => {
    // 后端不去首尾的 U+FEFF，按格式字符拒绝；U+001C–U+001F、U+0085 后端会去掉
    expect(nameIssue('\ufeff运营')).toBe('invisible');
    expect(nameIssue('运营\ufeff')).toBe('invisible');
    expect(nameIssue('\x1c运营\x85')).toBeNull();
  });

  it('allows line breaks only in multiline text', () => {
    expect(nameIssue('第一行\r\n第二行\r第三行\n', { multiline: true })).toBeNull();
    expect(nameIssue('运\n营')).toBe('invisible');
    for (const bad of ['\t', '\u2028', '\u200b', '\x0b']) {
      expect(nameIssue(`第一行${bad}第二行`, { multiline: true })).toBe('invisible');
    }
  });

  it.each(SLASHES)('rejects the slash %j in department names only', (slash) => {
    expect(nameIssue(`研发中心 ${slash} 平台部`, { path: true })).toBe('slash');
    expect(nameIssue(`研发中心 ${slash} 平台部`)).toBeNull();
  });

  it('reports invisible characters before slashes', () => {
    expect(nameIssue('平台\u200b部/', { path: true })).toBe('invisible');
    expect(nameIssue(' 平台部\u3000', { path: true })).toBeNull();
  });
});
