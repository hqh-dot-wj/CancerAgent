import { onScopeDispose, readonly, ref } from 'vue';
import { showProblem } from '@/api/problem';

/**
 * 弹窗里的提交。请求没回来之前弹窗不能关：关了也取消不了，失败还没人看得到。submitting 为真时，
 * 弹窗要去掉右上角和 Esc、禁用「取消」，提交按钮显示加载。
 * 提交途中整个页面被离开的，弹窗已经没了，失败改用消息提示。
 * @param onFailure 弹窗还在时怎么显示错误
 * @example
 * const { submitting, run } = useDialogSubmit((failure) => (error.value = problemMessage(failure)));
 * <ElDialog :close-on-press-escape="!submitting" :show-close="!submitting">
 */
export function useDialogSubmit(onFailure: (failure: unknown) => void) {
  const submitting = ref(false);
  let left = false;
  onScopeDispose(() => {
    left = true;
  });

  async function run(task: () => Promise<void>): Promise<void> {
    if (submitting.value) {
      return;
    }
    submitting.value = true;
    try {
      await task();
    } catch (failure) {
      (left ? showProblem : onFailure)(failure);
    } finally {
      submitting.value = false;
    }
  }

  /** hasLeft：成功以后还要在弹窗里接着做的，先看页面是不是已经离开了 */
  return { submitting: readonly(submitting), hasLeft: () => left, run };
}
