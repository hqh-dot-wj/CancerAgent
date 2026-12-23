<script setup lang="ts">
import { type ButtonType, ElButton } from 'element-plus';
import { ref } from 'vue';
import { confirmThenRun } from './confirm';

/**
 * 按钮加二次确认。后果写在确认框里，不做常驻提示。确认以后执行 @confirm，它返回 Promise 时
 * 确认按钮显示加载，完成后关框；失败时弹出错误提示。
 * @example
 * <ConfirmAction
 *   :label="t('accounts.disable')"
 *   :message="t('accounts.disableWarning')"
 *   type="danger"
 *   link
 *   @confirm="disableAccount(row.id).then(list.reload)"
 * />
 */
const props = withDefaults(
  defineProps<{
    /** 按钮文字，也是确认按钮的文字 */
    label: string;
    /** 确认框里写明的后果 */
    message: string;
    /** 确认框标题，默认同按钮文字 */
    title?: string;
    /** 按钮类型；danger 时确认按钮也是红色 */
    type?: ButtonType;
    /** 文字按钮（表格行内操作） */
    link?: boolean;
    onConfirm: () => unknown;
  }>(),
  { title: undefined, type: 'default', link: false },
);

const running = ref(false);

async function run(): Promise<void> {
  running.value = true;
  try {
    await props.onConfirm();
  } finally {
    running.value = false;
  }
}

function open(): Promise<void> {
  const options = {
    title: props.title ?? props.label,
    message: props.message,
    confirmText: props.label,
    danger: props.type === 'danger',
  };
  return confirmThenRun(options, run);
}
</script>

<template>
  <!-- 不在表格里的危险按钮用浅底：真正的红色按钮在确认框里 -->
  <ElButton
    :type="type"
    :link="link"
    :plain="type === 'danger' && !link"
    :loading="running"
    @click="open"
  >
    {{ label }}
  </ElButton>
</template>
