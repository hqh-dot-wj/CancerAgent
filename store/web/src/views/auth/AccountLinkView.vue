<script setup lang="ts">
import { ElAlert, ElButton, ElForm, ElFormItem, ElMessage, vLoading } from 'element-plus';
import { computed, reactive, ref, shallowRef } from 'vue';
import { useI18n } from 'vue-i18n';
import { useRoute } from 'vue-router';
import { acceptAccountLink, getAccountLink, startLinkTotp } from '@/api/accounts';
import { problemCode, problemMessage } from '@/api/problem';
import type { AccountLink, TotpSecret } from '@/api/types';
import PasswordPair from '@/components/auth/PasswordPair.vue';
import { isTotpCode } from '@/components/auth/totp';
import TotpCodeInput from '@/components/auth/TotpCodeInput.vue';
import TotpSecretCard from '@/components/auth/TotpSecretCard.vue';
import LoadFailure from '@/components/common/LoadFailure.vue';
import { useLatestLoad } from '@/composables/useLatestLoad';
import { useLoginAfterLink } from '@/composables/useSignOut';
import CenteredLayout from '@/layouts/CenteredLayout.vue';

/**
 * 设置密码、重置密码的一次性链接（store-v1.md 4.2）。仓库人员还没绑两步验证的，在这里一起绑：
 * 先拿到密钥显示二维码，填对验证码才能提交；绑过的只填现在的验证码。
 */
defineOptions({ name: 'AccountLinkView' });

const { t } = useI18n();
const route = useRoute();
const goToLogin = useLoginAfterLink();
const token = String(route.params.token);

const link = shallowRef<AccountLink>();
const secret = shallowRef<TotpSecret>();
const load = useLatestLoad();
const pair = ref<InstanceType<typeof PasswordPair>>();
const form = reactive({ password: '', code: '' });
const errors = reactive({ code: '', form: '' });
const submitting = ref(false);

const needsCode = computed(() => link.value !== undefined && link.value.totp !== 'none');
const ready = computed(
  () => form.password !== '' && (!needsCode.value || isTotpCode(form.code)) && !submitting.value,
);

function reload(): Promise<void> {
  return load.run(
    async () => {
      const found = await getAccountLink(token);
      return { found, key: found.totp === 'setup' ? await startLinkTotp(token) : undefined };
    },
    ({ found, key }) => {
      link.value = found;
      secret.value = key;
    },
  );
}

function onFailure(failure: unknown): void {
  const message = problemMessage(failure);
  if (problemCode(failure) === 'TOTP_INVALID') {
    form.code = '';
    errors.code = message;
  } else {
    errors.form = message;
  }
}

async function submit(): Promise<void> {
  Object.assign(errors, { code: '', form: '' });
  if (!ready.value || !pair.value?.check()) {
    return;
  }
  submitting.value = true;
  try {
    await acceptAccountLink(token, {
      password: form.password,
      totp_code: needsCode.value ? form.code : undefined,
    });
    ElMessage.success(t('link.done'));
    await goToLogin();
  } catch (failure) {
    onFailure(failure);
  } finally {
    submitting.value = false;
  }
}

void reload();
</script>

<template>
  <CenteredLayout>
    <div v-loading="load.loading" class="account-link">
      <template v-if="link">
        <h1 class="account-link__title">
          {{ t(link.purpose === 'setup' ? 'link.setup' : 'link.reset') }}
        </h1>
        <p class="account-link__email">{{ link.email }}</p>
        <ElForm label-position="top" @submit.prevent="submit">
          <PasswordPair ref="pair" v-model="form.password" :email="link.email" />
          <ElFormItem
            v-if="needsCode"
            :label="t(link.totp === 'setup' ? 'totp.bind' : 'totp.title')"
            :error="errors.code"
          >
            <TotpSecretCard v-if="secret" class="account-link__secret" :secret="secret" />
            <TotpCodeInput v-model="form.code" @update:model-value="errors.code = ''" />
          </ElFormItem>
          <ElAlert
            v-if="errors.form"
            class="account-link__error"
            type="error"
            :title="errors.form"
            :closable="false"
            show-icon
          />
          <ElButton
            class="account-link__submit"
            type="primary"
            size="large"
            native-type="submit"
            :loading="submitting"
            :disabled="!ready"
          >
            {{ t('link.submit') }}
          </ElButton>
        </ElForm>
      </template>
      <LoadFailure
        v-else-if="load.error"
        :error="load.error"
        :missing-text="t('errors.LINK_INVALID')"
        @retry="reload"
      />
    </div>
  </CenteredLayout>
</template>

<style scoped lang="scss">
.account-link {
  min-height: 120px;

  &__title {
    margin: 0 0 4px;
    font-size: 20px;
    font-weight: 600;
    text-align: center;
  }

  &__email {
    margin: 0 0 20px;
    color: var(--ap-text-secondary);
    text-align: center;
    overflow-wrap: anywhere;
  }

  &__secret {
    margin-bottom: 12px;
  }

  &__error {
    margin-bottom: 16px;
  }

  &__submit {
    width: 100%;
  }
}
</style>
