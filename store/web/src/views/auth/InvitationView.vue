<script setup lang="ts">
import { ElAlert, ElButton, ElForm, ElFormItem, ElInput, ElMessage, vLoading } from 'element-plus';
import { computed, reactive, ref, shallowRef } from 'vue';
import { useI18n } from 'vue-i18n';
import { useRoute } from 'vue-router';
import { acceptInvitation, getInvitation } from '@/api/accounts';
import { problemMessage } from '@/api/problem';
import type { InvitationInfo } from '@/api/types';
import PasswordPair from '@/components/auth/PasswordPair.vue';
import LoadFailure from '@/components/common/LoadFailure.vue';
import { useLatestLoad } from '@/composables/useLatestLoad';
import { useLoginAfterLink } from '@/composables/useSignOut';
import CenteredLayout from '@/layouts/CenteredLayout.vue';
import { hasInvisible } from '@/utils/invisible';
import { NAME_MAX_LENGTH } from '@/utils/limits';

/** 接受邀请：填姓名、设密码，成为发布者的 owner 或成员，然后去登录（store-v1.md 4.2） */
defineOptions({ name: 'InvitationView' });

const { t } = useI18n();
const route = useRoute();
const goToLogin = useLoginAfterLink();
const token = String(route.params.token);

const invitation = shallowRef<InvitationInfo>();
const load = useLatestLoad();
const pair = ref<InstanceType<typeof PasswordPair>>();
const form = reactive({ name: '', password: '' });
const errors = reactive({ name: '', form: '' });
const submitting = ref(false);
const ready = computed(() => form.name.trim() !== '' && form.password !== '' && !submitting.value);

function reload(): Promise<void> {
  return load.run(
    () => getInvitation(token),
    (found) => (invitation.value = found),
  );
}

async function submit(): Promise<void> {
  const name = form.name.trim();
  errors.name = hasInvisible(name) ? t('common.invisibleChar') : '';
  errors.form = '';
  if (!pair.value?.check() || errors.name || !ready.value) {
    return;
  }
  submitting.value = true;
  try {
    await acceptInvitation(token, { display_name: name, password: form.password });
    ElMessage.success(t('invitation.done'));
    await goToLogin();
  } catch (failure) {
    errors.form = problemMessage(failure);
  } finally {
    submitting.value = false;
  }
}

void reload();
</script>

<template>
  <CenteredLayout>
    <div v-loading="load.loading" class="invitation">
      <template v-if="invitation">
        <h1 class="invitation__title">
          {{ t('invitation.join', { name: invitation.publisher.display_name }) }}
        </h1>
        <p class="invitation__who">
          <span>{{ invitation.email }}</span>
          <span>{{ t(`members.role.${invitation.role}`) }}</span>
        </p>
        <ElForm label-position="top" @submit.prevent="submit">
          <ElFormItem :label="t('invitation.name')" :error="errors.name">
            <ElInput
              v-model="form.name"
              name="display_name"
              autocomplete="name"
              :maxlength="NAME_MAX_LENGTH"
              @input="errors.name = ''"
            />
          </ElFormItem>
          <PasswordPair ref="pair" v-model="form.password" :email="invitation.email" />
          <ElAlert
            v-if="errors.form"
            class="invitation__error"
            type="error"
            :title="errors.form"
            :closable="false"
            show-icon
          />
          <ElButton
            class="invitation__submit"
            type="primary"
            size="large"
            native-type="submit"
            :loading="submitting"
            :disabled="!ready"
          >
            {{ t('invitation.accept') }}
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
.invitation {
  min-height: 120px;

  &__title {
    margin: 0 0 4px;
    font-size: 20px;
    font-weight: 600;
    text-align: center;
    overflow-wrap: anywhere;
  }

  &__who {
    display: flex;
    flex-wrap: wrap;
    gap: 4px 12px;
    justify-content: center;
    margin: 0 0 20px;
    color: var(--ap-text-secondary);
    overflow-wrap: anywhere;
  }

  &__error {
    margin-bottom: 16px;
  }

  &__submit {
    width: 100%;
  }
}
</style>
