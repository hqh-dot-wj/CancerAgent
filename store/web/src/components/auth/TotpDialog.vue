<script setup lang="ts">
import { ElAlert, ElButton, ElDialog, ElForm, ElFormItem, ElInput, ElMessage } from 'element-plus';
import { computed, reactive, ref, shallowRef, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { confirmTotp, startTotp } from '@/api/accounts';
import { problemMessage } from '@/api/problem';
import type { TotpSecret } from '@/api/types';
import HiddenSubmit from '@/components/common/HiddenSubmit.vue';
import { useDialogSubmit } from '@/composables/useDialogSubmit';
import { PASSWORD_MAX_LENGTH } from '@/utils/limits';
import { isTotpCode } from './totp';
import TotpCodeInput from './TotpCodeInput.vue';
import TotpSecretCard from './TotpSecretCard.vue';

/**
 * 绑定、换绑两步验证：先验密码（换绑还要现在的验证码），再扫新的二维码、填新的验证码。
 * 第二步确认之前，旧的继续有效。
 */
const props = defineProps<{
  /** 已经绑过，这次是换绑 */
  bound: boolean;
}>();

const visible = defineModel<boolean>({ required: true });

const emit = defineEmits<{
  bound: [];
}>();

const { t } = useI18n();
const form = reactive({ password: '', currentCode: '', newCode: '' });
const secret = shallowRef<TotpSecret>();
const error = ref('');
const { submitting, run } = useDialogSubmit((failure) => {
  form.currentCode = '';
  form.newCode = '';
  error.value = problemMessage(failure);
});
const title = computed(() => t(props.bound ? 'totp.rebind' : 'totp.bind'));
const ready = computed(() => {
  if (secret.value) {
    return isTotpCode(form.newCode);
  }
  return form.password !== '' && (!props.bound || isTotpCode(form.currentCode));
});

watch(visible, (open) => {
  // 关掉以后也清空：密码和密钥不留在内存里
  Object.assign(form, { password: '', currentCode: '', newCode: '' });
  secret.value = undefined;
  if (open) {
    error.value = '';
  }
});

async function advance(): Promise<void> {
  if (!secret.value) {
    secret.value = await startTotp(form.password, props.bound ? form.currentCode : undefined);
    return;
  }
  await confirmTotp(form.newCode);
  ElMessage.success(t('totp.done'));
  visible.value = false;
  emit('bound');
}

async function submit(): Promise<void> {
  if (!ready.value) {
    return;
  }
  error.value = '';
  await run(advance);
}
</script>

<template>
  <ElDialog
    v-model="visible"
    :title="title"
    width="420px"
    append-to-body
    destroy-on-close
    :close-on-click-modal="false"
    :close-on-press-escape="!submitting"
    :show-close="!submitting"
  >
    <ElForm label-position="top" @submit.prevent="submit">
      <template v-if="secret">
        <TotpSecretCard class="totp-dialog__secret" :secret="secret" />
        <ElFormItem>
          <TotpCodeInput v-model="form.newCode" autofocus />
        </ElFormItem>
      </template>
      <template v-else>
        <ElFormItem :label="t('auth.password')">
          <ElInput
            v-model="form.password"
            type="password"
            name="password"
            size="large"
            autocomplete="current-password"
            show-password
            :maxlength="PASSWORD_MAX_LENGTH"
          />
        </ElFormItem>
        <ElFormItem v-if="bound" :label="t('totp.currentCode')">
          <TotpCodeInput v-model="form.currentCode" />
        </ElFormItem>
      </template>
      <ElAlert v-if="error" type="error" :title="error" :closable="false" show-icon />
      <HiddenSubmit />
    </ElForm>
    <template #footer>
      <ElButton :disabled="submitting" @click="visible = false">
        {{ t('common.cancel') }}
      </ElButton>
      <ElButton type="primary" :loading="submitting" :disabled="!ready" @click="submit">
        {{ t(secret ? 'totp.confirm' : 'totp.next') }}
      </ElButton>
    </template>
  </ElDialog>
</template>

<style scoped lang="scss">
.totp-dialog__secret {
  margin-bottom: 16px;
}
</style>
