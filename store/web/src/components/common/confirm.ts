import { type Action, ElMessageBox, type MessageBoxState } from 'element-plus';
import { showProblem } from '@/api/problem';
import { i18n } from '@/plugins/i18n';

/** 二次确认：危险操作的后果写在 message 里 */
export interface ConfirmOptions {
  title: string;
  message: string;
  confirmText: string;
  /** 确认按钮用红色 */
  danger?: boolean;
}

/**
 * 确认后在确认框里执行 action：确认按钮显示加载，执行完（成功或失败）再关框；取消、关闭直接关，
 * 执行途中关不掉，关了也取消不了。action 失败时弹出错误提示。
 */
export function confirmThenRun(
  options: ConfirmOptions,
  action: () => Promise<unknown>,
): Promise<void> {
  const beforeClose = (choice: Action, box: MessageBoxState, done: () => void): void => {
    if (box.confirmButtonLoading) {
      return;
    }
    if (choice !== 'confirm') {
      done();
      return;
    }
    box.confirmButtonLoading = true;
    box.cancelButtonClass = 'is-disabled';
    void action()
      .catch(showProblem)
      .finally(() => {
        box.confirmButtonLoading = false;
        done();
      });
  };
  return new Promise((resolve) => {
    void ElMessageBox.confirm(options.message, options.title, {
      type: 'warning',
      confirmButtonText: options.confirmText,
      cancelButtonText: i18n.global.t('common.cancel'),
      confirmButtonType: options.danger ? 'danger' : 'primary',
      closeOnClickModal: false,
      beforeClose,
      // 不用它返回的 Promise：执行途中换了页面、框被 ElMessageBox.close() 关掉时，那条路会抛错
      callback: () => resolve(),
    });
  });
}
