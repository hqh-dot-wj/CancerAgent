import { describe, expect, it } from 'vitest';
import { changeTexts, FOLD_LENGTH, foldedText, valueText } from './diffText';

describe('valueText', () => {
  it.each<[string, unknown, string | null]>([
    ['a missing value', undefined, null],
    ['null', null, null],
    ['an empty string', '', '""'],
    ['a template, newlines kept', '第一行\n{{#start.query#}}', '第一行\n{{#start.query#}}'],
    ['a number', 0.7, '0.7'],
    ['a boolean', false, 'false'],
    ['an array', ['a', 1], '[\n  "a",\n  1\n]'],
    ['an object', { mode: 'allow_model' }, '{\n  "mode": "allow_model"\n}'],
  ])('writes %s', (_what, value, text) => {
    expect(valueText(value)).toBe(text);
  });
});

describe('changeTexts', () => {
  it('writes each side on its own', () => {
    expect(changeTexts(undefined, 'gpt-4o')).toEqual([null, 'gpt-4o']);
    expect(changeTexts('', null)).toEqual(['""', null]);
  });

  it('falls back to JSON when both sides would read the same', () => {
    expect(changeTexts('1', 1)).toEqual(['"1"', '1']);
    expect(changeTexts(true, 'true')).toEqual(['true', '"true"']);
  });
});

describe('foldedText', () => {
  it(`leaves text up to ${FOLD_LENGTH} characters alone`, () => {
    expect(foldedText('字'.repeat(FOLD_LENGTH))).toBeNull();
  });

  it(`keeps the first ${FOLD_LENGTH} characters of longer text`, () => {
    expect(foldedText(`${'字'.repeat(FOLD_LENGTH)}尾`)).toBe(`${'字'.repeat(FOLD_LENGTH)}…`);
  });

  it('counts code points, so a surrogate pair is never cut in half', () => {
    const text = '😀'.repeat(FOLD_LENGTH + 1);

    expect(foldedText('😀'.repeat(FOLD_LENGTH))).toBeNull();
    expect(foldedText(text)).toBe(`${'😀'.repeat(FOLD_LENGTH)}…`);
  });
});
