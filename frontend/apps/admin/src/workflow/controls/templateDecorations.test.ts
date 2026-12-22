import { EditorState } from '@codemirror/state';
import { type DecorationSet, EditorView } from '@codemirror/view';
import { describe, expect, it } from 'vitest';
import {
  type ChipResolver,
  chipDecorations,
  type PlaceholderChip,
  placeholderChips,
  placeholderChipsField,
  setChipResolver,
} from './templateDecorations';

const KNOWN = new Set(['sys.user_id', 'start.query']);

const resolver: ChipResolver = {
  label: (namespace, name) => `${namespace.toUpperCase()} / ${name}`,
  valid: (namespace, name) => KNOWN.has(`${namespace}.${name}`),
};

const TEXT = '问：{{#start.query#}} 用户 {{#sys.user_id#}}{{#llm.text#}} {{#Bad.x#}}';

interface Shown {
  from: number;
  to: number;
  label: string;
  valid: boolean;
}

function shown(set: DecorationSet, length: number): Shown[] {
  const found: Shown[] = [];
  set.between(0, length, (from, to, decoration) => {
    const chip = (decoration.spec.widget as { chip: PlaceholderChip }).chip;
    found.push({ from, to, label: chip.label, valid: chip.valid });
  });
  return found;
}

/** 状态里的标签装饰：装饰和原子范围来自同一个字段，不用挂视图 */
function decorationsOf(state: EditorState): Shown[] {
  const sets = state.facet(EditorView.decorations).filter((item) => typeof item !== 'function');
  return sets.flatMap((set) => shown(set, state.doc.length));
}

function atomicOf(state: EditorState): Shown[] {
  const view = { state } as EditorView;
  return state
    .facet(EditorView.atomicRanges)
    .flatMap((source) => shown(source(view) as DecorationSet, state.doc.length));
}

describe('placeholderChips', () => {
  it('turns each well-formed placeholder into a chip at its position', () => {
    const chips = placeholderChips(TEXT, resolver);
    expect(chips.map((chip) => TEXT.slice(chip.from, chip.to))).toEqual([
      '{{#start.query#}}',
      '{{#sys.user_id#}}',
      '{{#llm.text#}}',
    ]);
    expect(chips.map((chip) => [chip.label, chip.valid])).toEqual([
      ['START / query', true],
      ['SYS / user_id', true],
      ['LLM / text', false],
    ]);
    expect(chips[2]?.raw).toBe('{{#llm.text#}}');
  });

  it('has no chips for plain text', () => {
    expect(placeholderChips('没有占位符 {{ x }}', resolver)).toEqual([]);
    expect(chipDecorations([]).size).toBe(0);
  });

  it('renders a chip with the label, the raw text on hover, and red when invalid', () => {
    const [chip] = placeholderChips('{{#llm.text#}}', resolver);
    const set = chipDecorations(chip ? [chip] : []);
    let element: HTMLElement | undefined;
    set.between(0, 1, (_from, _to, decoration) => {
      element = decoration.spec.widget.toDOM();
    });
    expect(element?.textContent).toBe('LLM / text');
    expect(element?.title).toBe('{{#llm.text#}}');
    expect(element?.className).toBe('template-chip is-invalid');
  });
});

describe('placeholderChipsField', () => {
  it('decorates chips as atomic ranges and follows document changes', () => {
    const state = EditorState.create({
      doc: 'a{{#sys.user_id#}}',
      extensions: placeholderChipsField(resolver),
    });
    const chip = { from: 1, to: 18, label: 'SYS / user_id', valid: true };
    expect(decorationsOf(state)).toEqual([chip]);
    expect(atomicOf(state)).toEqual([chip]);
    const changed = state.update({ changes: { from: 0, insert: 'xyz' } }).state;
    expect(atomicOf(changed)).toEqual([{ ...chip, from: 4, to: 21 }]);
  });

  it('recomputes labels when the resolver changes', () => {
    const state = EditorState.create({
      doc: '{{#llm.text#}}',
      extensions: placeholderChipsField(resolver),
    });
    expect(decorationsOf(state)[0]?.valid).toBe(false);
    const next = state.update({ effects: setChipResolver.of({ ...resolver, valid: () => true }) });
    expect(decorationsOf(next.state)[0]).toMatchObject({ label: 'LLM / text', valid: true });
  });
});
