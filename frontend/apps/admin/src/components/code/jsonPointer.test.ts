import { json } from '@codemirror/lang-json';
import { EditorState } from '@codemirror/state';
import { describe, expect, it } from 'vitest';
import { markDecorations, markedRanges, marksEffect, marksExtension } from './issueMarks';
import { pointerRange, pointerSegments } from './jsonPointer';

const SCHEMA = `{
  "type": "object",
  "properties": {
    "text": { "type": "strin", "enum": ["a", "b/c"] },
    "a/b": { "type": "integer" }
  },
  "required": ["text", "missing"]
}`;

function stateOf(doc: string): EditorState {
  return EditorState.create({ doc, extensions: [json(), marksExtension()] });
}

function textAt(state: EditorState, pointer: string): string | null {
  const range = pointerRange(state, pointer);
  return range ? state.sliceDoc(range.from, range.to) : null;
}

describe('pointerSegments', () => {
  it('splits and unescapes', () => {
    expect(pointerSegments('')).toEqual([]);
    expect(pointerSegments('/properties/a~1b/type')).toEqual(['properties', 'a/b', 'type']);
    expect(pointerSegments('/m~0n')).toEqual(['m~n']);
    expect(pointerSegments('properties')).toEqual([]);
  });
});

describe('pointerRange', () => {
  const state = stateOf(SCHEMA);

  it('marks a scalar value itself', () => {
    expect(textAt(state, '/properties/text/type')).toBe('"strin"');
    expect(textAt(state, '/properties/text/enum/1')).toBe('"b/c"');
    expect(textAt(state, '/required/1')).toBe('"missing"');
    expect(textAt(state, '/properties/a~1b/type')).toBe('"integer"');
  });

  it('marks the key of an object or array value', () => {
    expect(textAt(state, '/properties/text')).toBe('"text"');
    expect(textAt(state, '/required')).toBe('"required"');
  });

  it('stops at the deepest part that exists', () => {
    expect(textAt(state, '/properties/text/maxLength')).toBe('"text"');
    expect(textAt(state, '/required/5')).toBe('"required"');
    expect(textAt(state, '/nope/deeper')).toBe('{');
    expect(textAt(state, '')).toBe('{');
  });

  it('copes with broken JSON and empty documents', () => {
    expect(textAt(stateOf('{ "type": "object", "properties": { "x": '), '/type')).toBe('"object"');
    expect(pointerRange(stateOf(''), '/type')).toBeNull();
  });
});

describe('issue marks', () => {
  it('merges the messages of one place and replaces the whole batch', () => {
    const state = stateOf(SCHEMA);
    const marks = [
      { pointer: '/properties/text/type', message: '不支持的类型' },
      { pointer: '/properties/text/type', message: '要是字符串' },
      { pointer: '/required/1', message: '没有这个属性' },
    ];
    expect(markDecorations(state, marks).size).toBe(2);

    const marked = state.update({ effects: marksEffect(state, marks) }).state;
    expect(markedRanges(marked).map((range) => range.title)).toEqual([
      '不支持的类型\n要是字符串',
      '没有这个属性',
    ]);
    const cleared = marked.update({ effects: marksEffect(marked, []) }).state;
    expect(markedRanges(cleared)).toEqual([]);
  });

  it('moves the marks along with edits', () => {
    const state = stateOf('{"type": "strin"}');
    const marked = state.update({
      effects: marksEffect(state, [{ pointer: '/type', message: '不支持' }]),
    }).state;
    const edited = marked.update({ changes: { from: 0, insert: '\n' } }).state;
    const [range] = markedRanges(edited);
    expect(range && edited.sliceDoc(range.from, range.to)).toBe('"strin"');
  });
});
