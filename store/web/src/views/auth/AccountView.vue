<script setup lang="ts">
import { ElButton, ElDescriptions, ElDescriptionsItem } from 'element-plus';
import { computed, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import { showProblem } from '@/api/problem';
import TotpDialog from '@/components/auth/TotpDialog.vue';
import PageHeader from '@/components/common/PageHeader.vue';
import StatusTag from '@/components/common/StatusTag.vue';
import { useSignOut } from '@/composables/useSignOut';
import { useSessionStore } from '@/stores/session';
import { EMPTY_VALUE } from '@/utils/format';

/** 账号设置：自己的资料、绑定或换绑两步验证、退出 */
defineOptions({ name: 'AccountView' });

const { t } = useI18n();
const session = useSessionStore();
const signOut = useSignOut();
const binding = ref(false);

const me = computed(() => session.me);
const role = computed(() => {
  const { staff_role: staffRole, publisher } = me.value ?? {};
  if (staffRole) {
    return t(`accounts.staffRole.${staffRole}`);
  }
  return publisher ? t(`members.role.${publisher.role}`) : EMPTY_VALUE;
});

function onBound(): void {
  session.refresh().catch(showProblem);
}
</script>

<template>
  <div v-if="me" class="account">
    <PageHeader :title="t('account.title')">
      <template #actions>
        <ElButton @click="signOut">{{ t('auth.logout') }}</ElButton>
      </template>
    </PageHeader>
    <ElDescriptions class="account__info" :column="1" border label-width="120px">
      <ElDescriptionsItem :label="t('account.name')">{{ me.display_name }}</ElDescriptionsItem>
      <ElDescriptionsItem :label="t('auth.email')">{{ me.email }}</ElDescriptionsItem>
      <ElDescriptionsItem v-if="me.publisher" :label="t('packages.columns.publisher')">
        {{ me.publisher.display_name }}
      </ElDescriptionsItem>
      <ElDescriptionsItem :label="t('members.columns.role')">{{ role }}</ElDescriptionsItem>
      <ElDescriptionsItem :label="t('totp.title')">
        <div class="account__totp">
          <StatusTag
            :tone="me.totp_enabled ? 'success' : 'info'"
            :label="t(me.totp_enabled ? 'totp.bound' : 'totp.unbound')"
          />
          <ElButton link type="primary" @click="binding = true">
            {{ t(me.totp_enabled ? 'totp.rebindAction' : 'totp.bindAction') }}
          </ElButton>
        </div>
      </ElDescriptionsItem>
    </ElDescriptions>
    <TotpDialog v-model="binding" :bound="me.totp_enabled" @bound="onBound" />
  </div>
</template>

<style scoped lang="scss">
.account {
  &__info {
    max-width: 640px;
  }

  &__totp {
    display: flex;
    gap: 12px;
    align-items: center;
  }
}
</style>
