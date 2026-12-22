import { Annotation, type ChangeSpec, EditorState, type Extension, Prec } from '@codemirror/state';
import { EditorView, keymap, type ViewUpdate } from '@codemirror/view';

/**
 * 模板编辑器（CodeMirror 6）的几项行为，写成扩展，方便不挂载视图就测：
 * 长度上限、单行、输入 {{ 时弹变量选择器、外部改值时只替换不同的那一段。
 */

/** 外部（props）同步进来的修改：不回传 update:modelValue，不进编辑器自己的撤销历史 */
export const externalChange = Annotation.define<boolean>();

/** 超过上限的修改整笔不接受（粘贴一大段也一样）；外部同步用 filter: false 绕过 */
export function maxLengthFilter(max: number): Extension {
  return EditorState.transactionFilter.of((tr) =>
    tr.docChanged && tr.newDoc.length > max ? [] : tr,
  );
}

/**
 * 单行：回车不换行；粘贴进来的换行换成空格。CodeMirror 里换行算一个字符，换成一个空格后长度不变，
 * 光标位置不受影响。
 */
export function singleLine(): Extension {
  const swallowEnter = Prec.highest(keymap.of([{ key: 'Enter', run: () => true }]));
  const joinLines = EditorState.transactionFilter.of((tr) => {
    const doc = tr.newDoc;
    if (!tr.docChanged || doc.lines === 1) {
      return tr;
    }
    const breaks: ChangeSpec[] = [];
    for (let line = 1; line < doc.lines; line += 1) {
      const end = doc.line(line).to;
      breaks.push({ from: end, to: end + 1, insert: ' ' });
    }
    return [tr, { changes: breaks, sequential: true }];
  });
  return [swallowEnter, joinLines];
}

/** 原文里要换掉的一段：[from, to) */
export interface TextRange {
  from: number;
  to: number;
}

/** 打字打出 {{ 时回调，range 是这两个花括号；粘贴、外部同步进来的不算 */
export function braceTrigger(onTrigger: (range: TextRange) => void): Extension {
  return EditorView.updateListener.of((update: ViewUpdate) => {
    const typed = update.transactions.some((tr) => tr.isUserEvent('input.type'));
    const { main } = update.state.selection;
    if (!update.docChanged || !typed || !main.empty) {
      return;
    }
    const head = main.head;
    if (update.state.sliceDoc(head - 2, head) === '{{') {
      onTrigger({ from: head - 2, to: head });
    }
  });
}

/** 把 current 改成 next 要换掉的最短一段（去掉相同的开头和结尾），光标不会因为外部同步跳到开头 */
export function minimalChange(current: string, next: string): ChangeSpec | null {
  if (current === next) {
    return null;
  }
  let start = 0;
  const shorter = Math.min(current.length, next.length);
  while (start < shorter && current[start] === next[start]) {
    start += 1;
  }
  let end = 0;
  const room = shorter - start;
  while (end < room && current[current.length - 1 - end] === next[next.length - 1 - end]) {
    end += 1;
  }
  return {
    from: start,
    to: current.length - end,
    insert: next.slice(start, next.length - end),
  };
}

/** 只读：不能改、不能聚焦输入 */
export function editableState(disabled: boolean): Extension {
  return [EditorView.editable.of(!disabled), EditorState.readOnly.of(disabled)];
}
