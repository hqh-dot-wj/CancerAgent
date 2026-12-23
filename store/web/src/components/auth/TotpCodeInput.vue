<script setup lang="ts">
import { ElInput, type InputInstance } from 'element-plus';
import { onMounted, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import { toTotpCode } from './totp';

/** 六位验证码：只收数字，手机键盘出数字，浏览器能自动填。不写 maxlength，浏览器会按它先截断粘贴的内容 */
const props = withDefaults(
  defineProps<{
    /** 一出现就把光标放进来（登录的第二步） */
    autofocus?: boolean;
  }>(),
  { autofocus: false },
);

const model = defineModel<string>({ required: true });

const { t } = useI18n();
const input = ref<InputInstance>();

onMounted(() => {
  if (props.autofocus) {
    input.value?.focus();
  }
});
</script>

<template>
  <ElInput
    ref="input"
    :model-value="model"
    name="totp_code"
    size="large"
    inputmode="numeric"
    autocomplete="one-time-code"
    :placeholder="t('totp.code')"
    :aria-label="t('totp.code')"
    @update:model-value="model = toTotpCode(String($event))"
  />
</template>
