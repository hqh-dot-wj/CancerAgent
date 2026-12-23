<script setup lang="ts">
import { ElAlert, ElButton, ElForm, ElFormItem, ElInput } from 'element-plus';
import { computed, reactive, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import { useRoute, useRouter } from 'vue-router';
import { problemCode, problemMessage } from '@/api/problem';
import { isTotpCode } from '@/components/auth/totp';
import TotpCodeInput from '@/components/auth/TotpCodeInput.vue';
import CenteredLayout from '@/layouts/CenteredLayout.vue';
import { safeRedirect } from '@/router/redirect';
import { useSessionStore } from '@/stores/session';
import { EMAIL_MAX_LENGTH, EMAIL_PATTERN, PASSWORD_MAX_LENGTH } from '@/utils/limits';

/**
 * 登录：先填邮箱和密码；绑过两步验证的账号，后端返回 TOTP_REQUIRED，再填验证码，
 * 连同邮箱和密码重新提交一次。
 */
defineOptions({ name: 'LoginView' });

const { t } = useI18n();
const route = useRoute();
const router = useRouter();
const session = useSessionStore();

const form = reactive({ email: '', password: '', code: '' });
const step = ref<'password' | 'code'>('password');
const submitting = ref(false);
/** 用着的时候会话过期跳过来的，一进来就写明 */
const error = ref(session.expired ? t('errors.UNAUTHENTICATED') : '');

const ready = computed(() =>
  step.value === 'code' ? isTotpCode(form.code) : form.email.trim() !== '' && form.password !== '',
);

function onFailure(failure: unknown): void {
  const code = problemCode(failure);
  form.code = '';
  if (code === 'TOTP_REQUIRED') {
    step.value = 'code';
    return;
  }
  if (code !== 'TOTP_INVALID') {
    // 密码在这期间不再有效（账号锁了、改了密码）：回到第一步
    step.value = 'password';
  }
  error.value = problemMessage(failure);
}

function back(): void {
  step.value = 'password';
  form.code = '';
  error.value = '';
}

async function submit(): Promise<void> {
  if (!ready.value || submitting.value) {
    return;
  }
  const email = form.email.trim();
  if (!EMAIL_PATTERN.test(email)) {
    error.value = t('common.emailInvalid');
    return;
  }
  submitting.value = true;
  error.value = '';
  try {
    await session.login({
      email,
      password: form.password,
      totp_code: step.value === 'code' ? form.code : undefined,
    });
    await router.replace(safeRedirect(route.query.redirect));
  } catch (failure) {
    onFailure(failure);
  } finally {
    submitting.value = false;
  }
}
</script>

<template>
  <CenteredLayout>
    <h1 class="login__title">{{ t('app.name') }}</h1>
    <ElForm @submit.prevent="submit">
      <template v-if="step === 'password'">
        <ElFormItem>
          <ElInput
            v-model="form.email"
            size="large"
            type="email"
            name="email"
            autocomplete="username"
            :maxlength="EMAIL_MAX_LENGTH"
            :placeholder="t('auth.email')"
            :aria-label="t('auth.email')"
          />
        </ElFormItem>
        <ElFormItem>
          <ElInput
            v-model="form.password"
            size="large"
            type="password"
            name="password"
            autocomplete="current-password"
            show-password
            :maxlength="PASSWORD_MAX_LENGTH"
            :placeholder="t('auth.password')"
            :aria-label="t('auth.password')"
          />
        </ElFormItem>
      </template>
      <template v-else>
        <p class="login__email">{{ form.email }}</p>
        <ElFormItem>
          <TotpCodeInput v-model="form.code" autofocus />
        </ElFormItem>
      </template>
      <ElAlert
        v-if="error"
        class="login__error"
        type="error"
        :title="error"
        :closable="false"
        show-icon
      />
      <ElButton
        class="login__submit"
        type="primary"
        size="large"
        native-type="submit"
        :loading="submitting"
        :disabled="!ready"
      >
        {{ t('auth.login') }}
      </ElButton>
      <ElButton v-if="step === 'code'" class="login__back" link type="primary" @click="back">
        {{ t('auth.back') }}
      </ElButton>
    </ElForm>
  </CenteredLayout>
</template>

<style scoped lang="scss">
.login {
  &__title {
    margin: 0 0 24px;
    font-size: 20px;
    font-weight: 600;
    color: var(--ap-text-primary);
    text-align: center;
  }

  &__email {
    margin: 0 0 12px;
    color: var(--ap-text-secondary);
    text-align: center;
    overflow-wrap: anywhere;
  }

  &__error {
    margin-bottom: 16px;
  }

  &__submit {
    width: 100%;
  }

  &__back {
    display: block;
    margin: 12px auto 0;
  }
}
</style>
