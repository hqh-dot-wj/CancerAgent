import { describe, expect, it } from 'vitest';
import { parseTemplate, placeholderRegExp, templateRefs } from './template';

// 切分和去重的识别样例在 fixtures.test.ts（共用样例 templates.json）；这里测位置和正则的状态

describe('parseTemplate', () => {
  it('records where each segment starts and ends', () => {
    const text = '问：{{#start.query#}}。';
    const segments = parseTemplate(text);
    expect(segments).toEqual([
      { kind: 'text', text: '问：', from: 0, to: 2 },
      {
        kind: 'ref',
        namespace: 'start',
        name: 'query',
        raw: '{{#start.query#}}',
        from: 2,
        to: 19,
      },
      { kind: 'text', text: '。', from: 19, to: 20 },
    ]);
    for (const segment of segments) {
      const raw = segment.kind === 'ref' ? segment.raw : segment.text;
      expect(text.slice(segment.from, segment.to)).toBe(raw);
    }
  });

  it('keeps braces that are not placeholders in the text', () => {
    expect(parseTemplate('{{start.query}} {{#Start.query#}}')).toEqual([
      { kind: 'text', text: '{{start.query}} {{#Start.query#}}', from: 0, to: 33 },
    ]);
  });
});

describe('templateRefs', () => {
  it('dedupes by first appearance', () => {
    expect(templateRefs('{{#a.x#}}{{#b.y#}}{{#a.x#}}')).toEqual([
      ['a', 'x'],
      ['b', 'y'],
    ]);
  });

  it('does not share regex state between calls', () => {
    const first = placeholderRegExp();
    expect(first.exec('{{#a.x#}}')).not.toBeNull();
    expect(placeholderRegExp().lastIndex).toBe(0);
    expect(templateRefs('{{#a.x#}}')).toEqual([['a', 'x']]);
  });
});
