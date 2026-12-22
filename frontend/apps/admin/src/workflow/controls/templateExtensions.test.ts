import { EditorState } from '@codemirror/state';
import { describe, expect, it } from 'vitest';
import { maxLengthFilter, minimalChange, singleLine } from './templateExtensions';

function apply(current: string, next: string): string {
  const change = minimalChange(current, next);
  if (!change) {
    return current;
  }
  return EditorState.create({ doc: current }).update({ changes: change }).state.doc.toString();
}

describe('maxLengthFilter', () => {
  const state = EditorState.create({ doc: 'abc', extensions: maxLengthFilter(4) });

  it('accepts changes up to the limit and rejects the whole change past it', () => {
    expect(state.update({ changes: { from: 3, insert: 'd' } }).state.doc.toString()).toBe('abcd');
    expect(state.update({ changes: { from: 3, insert: 'de' } }).state.doc.toString()).toBe('abc');
  });

  it('lets unfiltered transactions through (outside updates)', () => {
    const tr = state.update({ changes: { from: 3, insert: 'defg' }, filter: false });
    expect(tr.state.doc.toString()).toBe('abcdefg');
  });
});

describe('singleLine', () => {
  const state = EditorState.create({ doc: 'ab', extensions: singleLine() });

  it('turns line breaks into spaces, keeping the length', () => {
    const tr = state.update({ changes: { from: 1, insert: '\n1\r\n2\n' } });
    expect(tr.state.doc.toString()).toBe('a 1 2 b');
    expect(tr.state.doc.lines).toBe(1);
  });

  it('leaves single-line edits alone', () => {
    expect(state.update({ changes: { from: 2, insert: 'c' } }).state.doc.toString()).toBe('abc');
  });
});

describe('minimalChange', () => {
  it('replaces only the part that differs', () => {
    expect(minimalChange('hello world', 'hello there world')).toEqual({
      from: 6,
      to: 6,
      insert: 'there ',
    });
    expect(minimalChange('abcabc', 'abc')).toEqual({ from: 3, to: 6, insert: '' });
    expect(minimalChange('same', 'same')).toBeNull();
  });

  it('always ends with the new text', () => {
    const pairs: [string, string][] = [
      ['', 'abc'],
      ['abc', ''],
      ['aaa', 'aaaa'],
      ['{{#a.b#}}', '{{#a.c#}}'],
      ['xyz', 'zyx'],
    ];
    for (const [current, next] of pairs) {
      expect(apply(current, next)).toBe(next);
    }
  });
});
