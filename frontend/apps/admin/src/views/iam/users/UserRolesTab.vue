<script setup lang="ts">
import { Can, useCan } from '@agent-platform/auth';
import { ElButton, ElMessage, ElOption, ElSelect } from 'element-plus';
import { computed, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import { showProblem } from '@/api/problem';
import type { RoleOut } from '@/api/roles';
import { setUserRoles, type UserOut } from '@/api/users';
import { confirmed } from '@/components/common/confirm';
import EmptyState from '@/components/common/EmptyState.vue';
import RoleTags from './RoleTags.vue';
import { sameIds } from './userForm';
import {
  type Actor,
  roleOptions,
  type SuperAdminChange,
  superAdminChange,
  withRoles,
} from './userRules';

/**
 * 角色页签：直接绑定的角色；编辑时多选、整体替换（PUT /users/{id}/roles）。
 * 超级管理员只有超级管理员能授予或撤销，超出自己权限的角色也选不了、删不掉；
 * 授予或撤销超级管理员要再确认一次。editable 由调用方按账号规则给出（不能改自己的角色）。
 */
const props = defineProps<{
  user: UserOut;
  roles: RoleOut[];
  actor: Actor;
  editable: boolean;
}>();

const emit = defineEmits<{
  changed: [user: UserOut];
}>();

const { t } = useI18n();
const { has } = useCan();
const editing = ref(false);
const saving = ref(false);
const draft = ref<string[]>([]);

const currentIds = computed(() => props.user.roles.map((role) => role.id));
const options = computed(() => roleOptions(props.roles, props.user.roles, props.actor));
const canEdit = computed(() => props.editable && has('iam.role.read') && props.roles.length > 0);

function startEdit(): void {
  draft.value = [...currentIds.value];
  editing.value = true;
}

/** 授予或撤销超级管理员时确认；取消返回 false */
function confirmSuperAdmin(change: SuperAdminChange): Promise<boolean> {
  const title = t(`users.actions.${change}SuperAdmin`);
  const message = t(`users.confirm.${change}SuperAdmin`, { name: props.user.display_name });
  return confirmed({ title, message, confirmText: title, danger: true });
}

async function save(): Promise<void> {
  if (sameIds(draft.value, currentIds.value)) {
    editing.value = false;
    return;
  }
  const change = superAdminChange(currentIds.value, draft.value);
  if (change && !(await confirmSuperAdmin(change))) {
    return;
  }
  saving.value = true;
  try {
    const roles = await setUserRoles(props.user.id, draft.value);
    emit('changed', withRoles(props.user, roles));
    editing.value = false;
    ElMessage.success(t('users.toast.saved'));
  } catch (error) {
    showProblem(error);
  } finally {
    saving.value = false;
  }
}
</script>

<template>
  <div class="user-roles">
    <template v-if="editing">
      <ElSelect
        v-model="draft"
        multiple
        filterable
        :placeholder="t('users.roleFilter')"
        :aria-label="t('users.fields.roles')"
      >
        <ElOption
          v-for="option in options"
          :key="option.id"
          :value="option.id"
          :label="option.name"
          :disabled="option.disabled"
        >
          <span :class="{ 'user-roles__super': option.isSystem && !option.disabled }">
            {{ option.name }}
          </span>
        </ElOption>
      </ElSelect>
      <div class="user-roles__actions">
        <ElButton @click="editing = false">{{ t('common.cancel') }}</ElButton>
        <ElButton type="primary" :loading="saving" @click="save">{{ t('users.save') }}</ElButton>
      </div>
    </template>
    <template v-else>
      <Can perm="iam.role.assign">
        <div v-if="canEdit" class="user-roles__toolbar">
          <ElButton @click="startEdit">{{ t('users.edit') }}</ElButton>
        </div>
      </Can>
      <RoleTags v-if="user.roles.length > 0" :roles="user.roles" />
      <EmptyState v-else :text="t('users.rolesEmpty')" />
    </template>
  </div>
</template>

<style scoped lang="scss">
.user-roles {
  &__toolbar,
  &__actions {
    display: flex;
    gap: 8px;
    justify-content: flex-end;
  }

  &__toolbar {
    margin-bottom: 12px;
  }

  &__actions {
    margin-top: 12px;
  }

  &__super {
    font-weight: 600;
    color: var(--el-color-danger);
  }
}
</style>
