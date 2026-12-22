import { shallowReactive } from 'vue';

export interface DialogTarget<T> {
  /** 弹窗正在编辑的对象；第一次打开前为空，弹窗用 v-if 等它有值再挂载 */
  target: T | undefined;
  open: boolean;
  show(item: T): void;
}

/**
 * 行操作打开的弹窗（编辑、换 Key）：记下是哪一行，再打开。关闭后 target 保留，
 * 关闭动画期间内容不变。模板里直接写 v-model="edit.open"、:item="edit.target"。
 */
export function useDialogTarget<T>(): DialogTarget<T> {
  const state: DialogTarget<T> = shallowReactive({
    target: undefined,
    open: false,
    show(item: T) {
      state.target = item;
      state.open = true;
    },
  });
  return state;
}
