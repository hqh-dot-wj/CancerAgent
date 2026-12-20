<script setup lang="ts">
import { type ButtonType, type ComponentSize, ElButton } from 'element-plus';
import { ref } from 'vue';
import { showProblem } from '@/api/problem';
import { confirmThenRun } from './confirm';

/**
 * 按钮 + 二次确认。风险说明（不可逆、涉及权限的后果）写在确认框里，不做常驻提示。
 * 确认后执行 @confirm；它返回 Promise 时确认按钮与本按钮显示加载，完成后关闭确认框。
 * 失败时默认弹出错误提示（后端 detail / title）；要自己处理就监听 @error。
 * @example
 * <ConfirmAction
 *   :label="t('iam.users.disable')"
 *   :message="t('iam.users.disableConfirm', { name: row.display_name })"
 *   type="danger"
 *   link
 *   @confirm="disableUser(row.id).then(list.reload)"
 * />
 */
const props = withDefaults(
  defineProps<{
    /** 按钮文字 */
    label: string;
    /** 确认框里的风险说明，如「停用后该用户的所有会话立即失效」 */
    message: string;
    /** 确认框标题，默认同按钮文字 */
    title?: string;
    /** 确认按钮文字，默认同按钮文字 */
    confirmText?: string;
    /** 按钮类型；danger 时确认按钮也是红色 */
    type?: ButtonType;
    /** 文字按钮（表格行内操作） */
    link?: boolean;
    size?: ComponentSize;
    /** 状态不允许时置灰（无权限时应直接不渲染，用 <Can>） */
    disabled?: boolean;
    /** 确认后执行；返回 Promise 时等待它完成 */
    onConfirm: () => unknown;
    /** 执行失败时调用；不传时弹出错误提示 */
    onError?: (error: unknown) => void;
  }>(),
  {
    title: undefined,
    confirmText: undefined,
    type: 'default',
    link: false,
    size: undefined,
    disabled: false,
    onError: undefined,
  },
);

const running = ref(false);

async function run(): Promise<void> {
  running.value = true;
  try {
    await props.onConfirm();
  } catch (error) {
    (props.onError ?? showProblem)(error);
  } finally {
    running.value = false;
  }
}

/** 确认时保持弹框并显示加载，执行完再关；取消、关闭直接关 */
function open(): Promise<void> {
  const options = {
    title: props.title ?? props.label,
    message: props.message,
    confirmText: props.confirmText ?? props.label,
    danger: props.type === 'danger',
  };
  return confirmThenRun(options, run);
}
</script>

<template>
  <ElButton
    :type="type"
    :link="link"
    :size="size"
    :disabled="disabled"
    :loading="running"
    @click="open"
  >
    {{ label }}
  </ElButton>
</template>
