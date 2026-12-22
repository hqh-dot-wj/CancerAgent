import { describe, expect, it } from 'vitest';
import { definition } from '../fixtures';
import { collapse, definitionDiff, descriptionDiff, lineDiff, stableJson } from './operationDiff';

function render(lines: ReturnType<typeof lineDiff>): string[] {
  const marks = { same: ' ', added: '+', removed: '-', skipped: '…' };
  return lines.map(
    (line) => `${marks[line.kind]}${line.kind === 'skipped' ? line.count : line.text}`,
  );
}

describe('operationDiff', () => {
  it('diffs line by line, removed lines before added ones', () => {
    expect(render(lineDiff('a\nb\nc', 'a\nx\nc'))).toEqual([' a', '-b', '+x', ' c']);
    expect(render(lineDiff('', 'new'))).toEqual(['+new']);
    expect(render(lineDiff('old', ''))).toEqual(['-old']);
    expect(render(lineDiff('a\nb', 'a\nb'))).toEqual([' a', ' b']);
    expect(render(lineDiff('a\nb\nc\nd', 'b\nc\ne'))).toEqual(['-a', ' b', ' c', '-d', '+e']);
  });

  it('falls back to remove-then-add when the changed middle is huge', () => {
    const before = Array.from({ length: 600 }, (_, i) => `old ${i}`).join('\n');
    const after = Array.from({ length: 600 }, (_, i) => `new ${i}`).join('\n');
    const lines = lineDiff(`head\n${before}\ntail`, `head\n${after}\ntail`);
    expect(lines).toHaveLength(1202);
    expect(lines[1]).toEqual({ kind: 'removed', text: 'old 0' });
    expect(lines[601]).toEqual({ kind: 'added', text: 'new 0' });
  });

  it('folds unchanged lines far from any change', () => {
    const before = ['1', '2', '3', '4', '5', '6', '7', '8', '9', '10'].join('\n');
    const after = before.replace('9', 'nine');
    expect(render(collapse(lineDiff(before, after), 2))).toEqual([
      '…6',
      ' 7',
      ' 8',
      '-9',
      '+nine',
      ' 10',
    ]);
    expect(render(collapse(lineDiff('a', 'a')))).toEqual(['…1']);
  });

  it('compares schemas by content, not key order', () => {
    expect(stableJson({ b: 1, a: { d: [{ z: 1, y: 2 }], c: null } })).toBe(
      stableJson({ a: { c: null, d: [{ y: 2, z: 1 }] }, b: 1 }),
    );
    const before = definition({ input_schema: { type: 'object', properties: { q: {} } } });
    const after = definition({ input_schema: { properties: { q: {} }, type: 'object' } });
    expect(definitionDiff(before, after)).toEqual([]);
  });

  it('lists only the changed sections of a definition', () => {
    const before = definition({ description: '查订单' });
    const after = definition({
      description: '查订单，也能退款',
      annotations: { destructive_hint: true },
    });
    const diff = definitionDiff(before, after);
    expect(diff.map((item) => item.section)).toEqual(['description', 'annotations']);
    expect(render(diff[0]?.lines ?? [])).toEqual(['-查订单', '+查订单，也能退款']);
  });

  it('shows the whole description of a new operation as added', () => {
    expect(render(descriptionDiff(null, definition({ description: '第一行\n第二行' })))).toEqual([
      '+第一行',
      '+第二行',
    ]);
  });
});
