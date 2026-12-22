/**
 * 画布的快捷键（admin-agent-v1.md 第 4.7 节）：Ctrl/⌘+Z 撤销，Ctrl/⌘+Shift+Z、Ctrl+Y 重做，
 * Delete、Backspace 删除选中的节点和线。只在画布或面板外框获得焦点时生效（画布根元素上监听 keydown）；
 * 输入框、CodeMirror 里的按键交给它们自己（撤销用它们自己的，删除是删字）。
 */

export type ShortcutAction = 'undo' | 'redo' | 'delete';

type KeyInput = Pick<KeyboardEvent, 'key' | 'ctrlKey' | 'metaKey' | 'shiftKey' | 'altKey'>;

const DELETE_KEYS: ReadonlySet<string> = new Set(['Delete', 'Backspace']);

/** 苹果设备上用 ⌘，其余用 Ctrl */
export const IS_MAC =
  typeof navigator !== 'undefined' &&
  /Mac|iPhone|iPad/i.test(navigator.platform || navigator.userAgent);

function modifierShortcut(event: KeyInput): ShortcutAction | null {
  const key = event.key.toLowerCase();
  if (key === 'z') {
    return event.shiftKey ? 'redo' : 'undo';
  }
  // Ctrl+Y 只认 Ctrl：⌘+Y 在 macOS 上是别的用途
  return key === 'y' && event.ctrlKey && !event.shiftKey ? 'redo' : null;
}

/** 按键对应的动作；不是画布的快捷键时为 null */
export function shortcutOf(event: KeyInput): ShortcutAction | null {
  if (event.altKey) {
    return null;
  }
  if (event.ctrlKey || event.metaKey) {
    return modifierShortcut(event);
  }
  return DELETE_KEYS.has(event.key) && !event.shiftKey ? 'delete' : null;
}

/** 按键落在输入框、下拉的输入、CodeMirror（contenteditable）里：交给它们自己 */
export function isEditableTarget(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) {
    return false;
  }
  if (target.isContentEditable || target.closest('[contenteditable="true"]')) {
    return true;
  }
  return target.matches('input, textarea, select');
}

/** 工具栏按钮悬停时显示的快捷键 */
export function shortcutLabel(action: 'undo' | 'redo', mac: boolean = IS_MAC): string {
  if (action === 'undo') {
    return mac ? '⌘Z' : 'Ctrl+Z';
  }
  return mac ? '⇧⌘Z' : 'Ctrl+Shift+Z / Ctrl+Y';
}
