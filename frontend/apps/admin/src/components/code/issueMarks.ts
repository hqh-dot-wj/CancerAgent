import { type EditorState, type Extension, StateEffect, StateField } from '@codemirror/state';
import { Decoration, type DecorationSet, EditorView } from '@codemirror/view';
import { pointerRange, type TextRange } from './jsonPointer';

/**
 * 编辑器里标出的问题（JSON 模式）：按 JSON Pointer 找到那一段，加波浪下划线，悬停看说明。
 * 标记跟着编辑移动；换一批问题时整批替换（空数组即清掉）。
 */

export interface CodeMark {
  /** 相对这份 JSON 的 Pointer，如 /properties/text/type；"" 是整个文档 */
  pointer: string;
  message: string;
}

interface MarkedRange extends TextRange {
  messages: string[];
}

const ISSUE_CLASS = 'cm-issue';

const replaceMarks = StateEffect.define<DecorationSet>();

const marksField = StateField.define<DecorationSet>({
  create: () => Decoration.none,
  update(marks, tr) {
    const replaced = tr.effects.findLast((effect) => effect.is(replaceMarks));
    return replaced ? (replaced.value as DecorationSet) : marks.map(tr.changes);
  },
  provide: (field) => EditorView.decorations.from(field),
});

export function marksExtension(): Extension {
  return marksField;
}

/** 同一段上的几个问题合成一个标记，说明逐行列出 */
function mergedRanges(state: EditorState, marks: readonly CodeMark[]): MarkedRange[] {
  const byRange = new Map<string, MarkedRange>();
  for (const mark of marks) {
    const range = pointerRange(state, mark.pointer);
    if (range && range.from < range.to) {
      const key = `${range.from}:${range.to}`;
      const entry = byRange.get(key) ?? { ...range, messages: [] };
      entry.messages.push(mark.message);
      byRange.set(key, entry);
    }
  }
  return [...byRange.values()];
}

export function markDecorations(state: EditorState, marks: readonly CodeMark[]): DecorationSet {
  const ranges = mergedRanges(state, marks).map((range) =>
    Decoration.mark({
      class: ISSUE_CLASS,
      attributes: { title: range.messages.join('\n') },
    }).range(range.from, range.to),
  );
  return Decoration.set(ranges, true);
}

/** 换成这一批问题的事务效果 */
export function marksEffect(state: EditorState, marks: readonly CodeMark[]) {
  return replaceMarks.of(markDecorations(state, marks));
}

/** 现在标着的几段（测试用） */
export function markedRanges(state: EditorState): (TextRange & { title: string })[] {
  const found: (TextRange & { title: string })[] = [];
  state.field(marksField, false)?.between(0, state.doc.length, (from, to, value) => {
    found.push({ from, to, title: String(value.spec.attributes?.title ?? '') });
  });
  return found;
}
