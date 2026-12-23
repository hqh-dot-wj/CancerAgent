<script setup lang="ts">
import { ElFormItem, ElInput } from 'element-plus';
import { reactive, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import { PASSWORD_MAX_LENGTH, PASSWORD_MIN_LENGTH } from '@/utils/limits';

/** 设新密码的两个输入框：密码、再输一次。提交前由父组件调 check()。 */
defineProps<{
  /** 让浏览器的密码管理器知道密码是哪个账号的 */
  email: string;
}>();

const password = defineModel<string>({ required: true });

const { t } = useI18n();
const again = ref('');
const errors = reactive({ password: '', again: '' });

function check(): boolean {
  errors.password =
    password.value.length < PASSWORD_MIN_LENGTH
      ? t('auth.passwordTooShort', { min: PASSWORD_MIN_LENGTH })
      : '';
  errors.again = again.value === password.value ? '' : t('auth.passwordMismatch');
  return errors.password === '' && errors.again === '';
}

defineExpose({ check });
</script>

<template>
  <input
    class="password-pair__email"
    type="text"
    name="username"
    autocomplete="username"
    :value="email"
    readonly
    tabindex="-1"
    aria-hidden="true"
  />
  <ElFormItem :label="t('auth.newPassword')" :error="errors.password">
    <ElInput
      v-model="password"
      type="password"
      name="new_password"
      autocomplete="new-password"
      show-password
      :maxlength="PASSWORD_MAX_LENGTH"
      @input="errors.password = ''"
    />
  </ElFormItem>
  <ElFormItem :label="t('auth.passwordAgain')" :error="errors.again">
    <ElInput
      v-model="again"
      type="password"
      name="new_password_again"
      autocomplete="new-password"
      show-password
      :maxlength="PASSWORD_MAX_LENGTH"
      @input="errors.again = ''"
    />
  </ElFormItem>
</template>

<style scoped lang="scss">
.password-pair__email {
  position: absolute;
  width: 1px;
  height: 1px;
  overflow: hidden;
  white-space: nowrap;
  clip-path: inset(50%);
}
</style>
