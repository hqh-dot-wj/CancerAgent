<script setup lang="ts">
import { Can } from '@agent-platform/auth';
import { ElButton, ElMessage } from 'element-plus';
import { ref } from 'vue';
import { useI18n } from 'vue-i18n';
import { showProblem } from '@/api/problem';
import { disableUser, enableUser, resetUserPassword, unlockUser, type UserOut } from '@/api/users';
import ConfirmAction from '@/components/common/ConfirmAction.vue';
import OnceSecretDialog from '@/components/common/OnceSecretDialog.vue';
import { useSessionStore } from '@/stores/session';
import UserDeleteDialog from './UserDeleteDialog.vue';
import UserProfileDialog from './UserProfileDialog.vue';
import { afterPasswordReset, type UserActionRules } from './userRules';

/**
 * 详情抽屉头部的操作。每个按钮先过功能权限码（<Can>），再看账号规则 rules
 * （对自己、对超级管理员不能做的操作不出现；停用 / 启用按状态二选一）。
 */
const props = defineProps<{
  user: UserOut;
  rules: UserActionRules;
  isSelf: boolean;
}>();

const emit = defineEmits<{
  changed: [user: UserOut];
  deleted: [];
}>();

type StatusAction = (userId: string) => Promise<UserOut>;

const { t } = useI18n();
const session = useSessionStore();
const editing = ref(false);
const deleting = ref(false);
const pending = ref(false);
const secretVisible = ref(false);
const secret = ref('');

/** 启用、解锁不需要确认 */
async function apply(action: StatusAction, toastKey: string): Promise<void> {
  pending.value = true;
  try {
    emit('changed', await action(props.user.id));
    ElMessage.success(t(toastKey));
  } catch (error) {
    showProblem(error);
  } finally {
    pending.value = false;
  }
}

async function disable(): Promise<void> {
  emit('changed', await disableUser(props.user.id));
  ElMessage.success(t('users.toast.disabled'));
}

async function resetPassword(): Promise<void> {
  const result = await resetUserPassword(props.user.id);
  secret.value = result.initial_password;
  secretVisible.value = true;
  emit('changed', afterPasswordReset(props.user));
}

/** 改了自己的姓名时顶部栏也要跟着变 */
function onSaved(user: UserOut): void {
  emit('changed', user);
  if (props.isSelf) {
    void session.refresh(0);
  }
}
</script>

<template>
  <div class="user-actions">
    <Can perm="iam.user.update">
      <ElButton v-if="rules.editProfile" @click="editing = true">
        {{ t('users.actions.editProfile') }}
      </ElButton>
    </Can>
    <Can perm="iam.user.disable">
      <ConfirmAction
        v-if="rules.disable"
        :label="t('users.actions.disable')"
        :message="t('users.confirm.disable', { name: user.display_name })"
        @confirm="disable"
      />
      <ElButton
        v-if="rules.enable"
        :loading="pending"
        @click="apply(enableUser, 'users.toast.enabled')"
      >
        {{ t('users.actions.enable') }}
      </ElButton>
      <ElButton
        v-if="rules.unlock"
        :loading="pending"
        @click="apply(unlockUser, 'users.toast.unlocked')"
      >
        {{ t('users.actions.unlock') }}
      </ElButton>
    </Can>
    <Can perm="iam.user.reset_password">
      <ConfirmAction
        v-if="rules.resetPassword"
        :label="t('users.actions.resetPassword')"
        :message="t('users.confirm.resetPassword', { name: user.display_name })"
        @confirm="resetPassword"
      />
    </Can>
    <Can perm="iam.user.delete">
      <ElButton v-if="rules.delete" type="danger" plain @click="deleting = true">
        {{ t('users.actions.delete') }}
      </ElButton>
    </Can>
  </div>
  <UserProfileDialog v-model="editing" :user="user" @saved="onSaved" />
  <UserDeleteDialog v-model="deleting" :user="user" @deleted="emit('deleted')" />
  <OnceSecretDialog
    v-model="secretVisible"
    :title="t('users.secret.newPassword')"
    :secret="secret"
    @closed="secret = ''"
  >
    {{ t('users.secret.context', { name: user.display_name, username: user.username }) }}
  </OnceSecretDialog>
</template>

<style scoped lang="scss">
.user-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;

  // 没有可用操作时不占头部的行距
  &:empty {
    display: none;
  }

  // ElButton 相邻时自带左外边距，这里统一用 gap
  :deep(.el-button + .el-button) {
    margin-left: 0;
  }
}
</style>
