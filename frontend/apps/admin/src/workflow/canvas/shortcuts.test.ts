import { describe, expect, it } from 'vitest';
import { isEditableTarget, shortcutLabel, shortcutOf } from './shortcuts';

function key(name: string, modifiers: Partial<KeyboardEventInit> = {}) {
  return new KeyboardEvent('keydown', { key: name, ...modifiers });
}

describe('shortcutOf', () => {
  it('reads undo and redo with Ctrl or ⌘', () => {
    expect(shortcutOf(key('z', { ctrlKey: true }))).toBe('undo');
    expect(shortcutOf(key('z', { metaKey: true }))).toBe('undo');
    expect(shortcutOf(key('Z', { ctrlKey: true, shiftKey: true }))).toBe('redo');
    expect(shortcutOf(key('z', { metaKey: true, shiftKey: true }))).toBe('redo');
    expect(shortcutOf(key('y', { ctrlKey: true }))).toBe('redo');
    expect(shortcutOf(key('y', { metaKey: true }))).toBeNull();
  });

  it('reads Delete and Backspace as delete', () => {
    expect(shortcutOf(key('Delete'))).toBe('delete');
    expect(shortcutOf(key('Backspace'))).toBe('delete');
    expect(shortcutOf(key('Delete', { ctrlKey: true }))).toBeNull();
  });

  it('leaves other keys alone', () => {
    expect(shortcutOf(key('z'))).toBeNull();
    expect(shortcutOf(key('z', { ctrlKey: true, altKey: true }))).toBeNull();
    expect(shortcutOf(key('a', { ctrlKey: true }))).toBeNull();
  });
});

describe('isEditableTarget', () => {
  it('is true inside inputs and contenteditable editors', () => {
    const input = document.createElement('input');
    const editor = document.createElement('div');
    editor.setAttribute('contenteditable', 'true');
    const line = document.createElement('span');
    editor.append(line);
    expect(isEditableTarget(input)).toBe(true);
    expect(isEditableTarget(document.createElement('textarea'))).toBe(true);
    expect(isEditableTarget(line)).toBe(true);
  });

  it('is false for the canvas and buttons', () => {
    expect(isEditableTarget(document.createElement('div'))).toBe(false);
    expect(isEditableTarget(document.createElement('button'))).toBe(false);
    expect(isEditableTarget(null)).toBe(false);
  });
});

describe('shortcutLabel', () => {
  it('uses ⌘ on Apple devices and Ctrl elsewhere', () => {
    expect(shortcutLabel('undo', true)).toBe('⌘Z');
    expect(shortcutLabel('redo', true)).toBe('⇧⌘Z');
    expect(shortcutLabel('undo', false)).toBe('Ctrl+Z');
    expect(shortcutLabel('redo', false)).toBe('Ctrl+Shift+Z / Ctrl+Y');
  });
});
