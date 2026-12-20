<script setup lang="ts">
import { safeRedirect } from '@agent-platform/auth';
import { ElAlert, ElButton, ElForm, ElFormItem, ElInput } from 'element-plus';
import { computed, reactive, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import { useRoute, useRouter } from 'vue-router';
import { problemMessage } from '@/api/problem';
import CenteredLayout from '@/layouts/CenteredLayout.vue';
import { useSessionStore } from '@/stores/session';

defineOptions({ name: 'LoginView' });

const { t } = useI18n();
const route = useRoute();
const router = useRouter();
const session = useSessionStore();

const form = reactive({ username: '', password: '' });
const submitting = ref(false);
const error = ref('');

const canSubmit = computed(
  () => form.username.trim() !== '' && form.password !== '' && !submitting.value,
);

async function submit(): Promise<void> {
  if (!canSubmit.value) {
    return;
  }
  submitting.value = true;
  error.value = '';
  try {
    await session.login({ username: form.username.trim(), password: form.password });
    // 待改密时守卫会改送到改密页
    await router.replace(safeRedirect(route.query.redirect, '/'));
  } catch (failure) {
    error.value = problemMessage(failure);
  } finally {
    submitting.value = false;
  }
}
</script>

<template>
  <CenteredLayout>
    <h1 class="login__title">{{ t('app.title') }}</h1>
    <ElForm class="login__form" @submit.prevent="submit">
      <ElFormItem>
        <ElInput
          v-model="form.username"
          size="large"
          name="username"
          autocomplete="username"
          :placeholder="t('auth.username')"
          :aria-label="t('auth.username')"
        />
      </ElFormItem>
      <ElFormItem>
        <ElInput
          v-model="form.password"
          type="password"
          size="large"
          name="password"
          autocomplete="current-password"
          show-password
          :placeholder="t('auth.password')"
          :aria-label="t('auth.password')"
        />
      </ElFormItem>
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
        :disabled="!canSubmit"
      >
        {{ t('auth.login') }}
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

  &__error {
    margin-bottom: 16px;
  }

  &__submit {
    width: 100%;
  }
}
</style>
