import { describe, expect, it } from 'vitest';
import { contentParts } from './hitFormat';

const CONTENT = '第一句。命中的第二句。第三句。';
const MIDDLE = '命中的第二句。';

describe('contentParts', () => {
  it('shows only the matched chunk while collapsed, with ellipses where text is hidden', () => {
    const hit = { content: CONTENT, matched_chunks: [MIDDLE] };
    expect(contentParts(hit, false)).toEqual({
      parts: [{ text: `…${MIDDLE}…`, match: false }],
      partial: true,
    });
    expect(contentParts({ content: CONTENT, matched_chunks: ['第一句。'] }, false).parts).toEqual([
      { text: '第一句。…', match: false },
    ]);
  });

  it('shows the whole paragraph with the matched chunk highlighted once expanded', () => {
    const hit = { content: CONTENT, matched_chunks: [MIDDLE] };
    expect(contentParts(hit, true)).toEqual({
      parts: [
        { text: '第一句。', match: false },
        { text: MIDDLE, match: true },
        { text: '第三句。', match: false },
      ],
      partial: false,
    });
  });

  it('falls back to the whole paragraph when no chunk narrows it down', () => {
    const whole = { parts: [{ text: CONTENT, match: false }], partial: false };
    // 没有命中分块、整段就是一块、表格分块带表头（在正文里找不到）
    expect(contentParts({ content: CONTENT }, false)).toEqual(whole);
    expect(contentParts({ content: CONTENT, matched_chunks: [CONTENT] }, false)).toEqual(whole);
    expect(contentParts({ content: CONTENT, matched_chunks: ['| 表头 |'] }, false)).toEqual(whole);
    // 第一块找不到时用下一块
    const next = contentParts({ content: CONTENT, matched_chunks: ['别处', MIDDLE] }, false);
    expect(next.parts[0]?.text).toBe(`…${MIDDLE}…`);
  });
});
