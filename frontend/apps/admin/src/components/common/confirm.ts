import {
  type Action,
  ElMessageBox,
  type ElMessageBoxOptions,
  type MessageBoxState,
} from 'element-plus';
import { showProblem } from '@/api/problem';
import { i18n } from '@/plugins/i18n';

/** 程序式二次确认（菜单项、提交前确认等放不了 ConfirmAction 按钮的地方） */
export interface ConfirmOptions {
  title: string;
  /** 风险说明，如「删除后无法恢复」 */
  message: string;
  confirmText: string;
  /** 确认按钮用红色 */
  danger?: boolean;
}

function boxOptions(options: ConfirmOptions): ElMessageBoxOptions {
  return {
    type: 'warning',
    confirmButtonText: options.confirmText,
    cancelButtonText: i18n.global.t('common.cancel'),
    confirmButtonType: options.danger ? 'danger' : 'primary',
    closeOnClickModal: false,
  };
}

/** 确认返回 true；取消或关闭返回 false */
export async function confirmed(options: ConfirmOptions): Promise<boolean> {
  try {
    await ElMessageBox.confirm(options.message, options.title, boxOptions(options));
    return true;
  } catch {
    return false;
  }
}

/**
 * 确认后在确认框里执行 action：确认按钮显示加载，执行完（成功或失败）再关框；取消、关闭直接关。
 * action 失败时交给 onError，默认弹出错误提示。
 */
export async function confirmThenRun(
  options: ConfirmOptions,
  action: () => Promise<unknown>,
  onError: (error: unknown) => void = showProblem,
): Promise<void> {
  const beforeClose = (choice: Action, box: MessageBoxState, done: () => void): void => {
    if (choice !== 'confirm') {
      done();
      return;
    }
    box.confirmButtonLoading = true;
    void action()
      .catch(onError)
      .finally(() => {
        box.confirmButtonLoading = false;
        done();
      });
  };
  try {
    await ElMessageBox.confirm(options.message, options.title, {
      ...boxOptions(options),
      beforeClose,
    });
  } catch {
    // 取消或关闭
  }
}
