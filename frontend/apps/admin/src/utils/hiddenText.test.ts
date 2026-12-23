import { describe, expect, it } from 'vitest';
import { textParts } from './hiddenText';

/** 标出来的部分用方括号围住 */
function shown(text: string): string {
  return textParts(text)
    .map((part) => (part.hidden ? `[${part.text}]` : part.text))
    .join('');
}

describe('textParts', () => {
  it('keeps ordinary text in one part', () => {
    const text = '第一行\n\t第二行\r\nthird 🚀 é';
    expect(textParts(text)).toEqual([{ text, hidden: false }]);
    expect(textParts('')).toEqual([]);
  });

  it.each([
    ['alice\u200b@example.test', 'alice[\\u200b]@example.test'],
    ['report\u202efdp.sh', 'report[\\u202e]fdp.sh'],
    ['\ufeffa\u001b[2Kb\u0000', '[\\ufeff]a[\\u001b][2Kb[\\u0000]'],
    ['a\u2028b\u2029', 'a[\\u2028]b[\\u2029]'],
    ['one\rtwo', 'one[\\u000d]two'],
    ['\ue000\u{e0041}', '[\\ue000][\\u{e0041}]'],
    ['\ud800x', '[\\ud800]x'],
    ['a\ufe0fb\u3164', 'a[\\ufe0f]b[\\u3164]'],
    ['😀\ufe0f\ufe0f\ufe0e', '😀\ufe0f[\\ufe0f][\\ufe0e]'],
  ])('marks what cannot be seen: %j', (text, expected) => {
    expect(shown(text)).toBe(expected);
  });

  it('leaves joined emoji alone, but not a joiner anywhere else', () => {
    const joined = '👩‍💻 👩🏽‍💻 ❤️‍🔥 👨‍👩‍👧 1\ufe0f\u20e3';
    expect(shown(joined)).toBe(joined);
    expect(shown('a\u200db 👩\u200d')).toBe('a[\\u200d]b 👩[\\u200d]');
  });
});
