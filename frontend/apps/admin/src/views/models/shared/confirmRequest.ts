import type { ReferenceOut, ReferencesOut } from '@/api/modelHub';
import type { LoadTask } from '@/composables/useLatestLoad';

/**
 * 交给 ActionConfirmDialog 的一次确认（停用、删除）。见 docs/design/model-hub-v2.md 第 7.3 节：
 * 停用、删除前先拉引用；删除时有引用就不给确认按钮，只列出引用。
 */
export interface ConfirmRequest {
  title: string;
  confirmText: string;
  /** 确认按钮用红色（删除） */
  danger?: boolean;
  /** 先拉引用；不传时不拉 */
  references?: LoadTask<ReferencesOut>;
  /** 说明文字，引用拉回来以后再算（没有引用时 items 为空） */
  message: (items: readonly ReferenceOut[]) => string;
  /** 有引用时不给确认按钮，只列出引用（删除） */
  blockWhenReferenced?: boolean;
  /** 确认后执行；成功后关框，失败时弹出错误提示、框留着 */
  run: () => Promise<unknown>;
}
