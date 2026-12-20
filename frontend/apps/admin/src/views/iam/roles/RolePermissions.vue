<script setup lang="ts">
import { ElButton, ElCheckbox, ElMessage } from 'element-plus';
import { computed, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { showProblem } from '@/api/problem';
import { type PermissionOut, type RoleOut, updateRole } from '@/api/roles';
import { useSessionStore } from '@/stores/session';
import {
  actorOf,
  groupPermissions,
  orderedPermissions,
  permissionBlock,
  samePermissions,
} from './roleRules';

defineOptions({ name: 'RolePermissions' });

/**
 * 「权限」页签：按目录分组列出复选框；超级管理员角色只显示「全部权限」。
 * editable（能管理这个角色）时可以勾选，「保存」整体替换 permissions；否则只读显示勾选状态。
 * 不能新勾的码置灰（悬停可见原因）：非超级管理员自己没有的码、角色已分配给部门时只能授予个人的码。
 */
const props = defineProps<{
  role: RoleOut;
  catalog: PermissionOut[];
  editable: boolean;
}>();

const emit = defineEmits<{
  saved: [role: RoleOut];
}>();

const { t } = useI18n();
const session = useSessionStore();
const draft = ref<Set<string>>(new Set(props.role.permissions));
const saving = ref(false);

const actor = computed(() => actorOf(session));
const sections = computed(() => groupPermissions(props.catalog));
const dirty = computed(() => !samePermissions(draft.value, props.role.permissions));

// 换了角色或保存后（已保存的码变了）才重置草稿；只是刷新列表（如成员数变了）时保留未保存的勾选
watch(
  () => `${props.role.id}:${props.role.permissions.join(',')}`,
  () => {
    draft.value = new Set(props.role.permissions);
  },
);

function blockOf(permission: PermissionOut) {
  return props.editable ? permissionBlock(permission, props.role, actor.value) : undefined;
}

function hint(permission: PermissionOut): string | undefined {
  const block = blockOf(permission);
  return block ? t(`roles.permissions.${block}`) : undefined;
}

function toggle(code: string, checked: boolean): void {
  const next = new Set(draft.value);
  if (checked) {
    next.add(code);
  } else {
    next.delete(code);
  }
  draft.value = next;
}

function revert(): void {
  draft.value = new Set(props.role.permissions);
}

async function save(): Promise<void> {
  saving.value = true;
  try {
    const permissions = orderedPermissions(draft.value, props.catalog);
    const role = await updateRole(props.role.id, { permissions });
    ElMessage.success(t('roles.saved'));
    emit('saved', role);
  } catch (error) {
    showProblem(error);
  } finally {
    saving.value = false;
  }
}
</script>

<template>
  <p v-if="role.is_system" class="role-permissions__all">{{ t('roles.permissions.all') }}</p>
  <div v-else class="role-permissions" :class="{ 'is-readonly': !editable }">
    <section v-for="section in sections" :key="section.group" class="role-permissions__section">
      <h3 class="role-permissions__group">{{ section.group }}</h3>
      <div class="role-permissions__items">
        <ElCheckbox
          v-for="permission in section.items"
          :key="permission.code"
          :model-value="draft.has(permission.code)"
          :disabled="!editable || blockOf(permission) !== undefined"
          :title="hint(permission)"
          :data-code="permission.code"
          @change="toggle(permission.code, Boolean($event))"
        >
          {{ permission.label }}
        </ElCheckbox>
      </div>
    </section>
    <div v-if="editable" class="role-permissions__footer">
      <ElButton :disabled="!dirty || saving" @click="revert">
        {{ t('roles.permissions.reset') }}
      </ElButton>
      <ElButton type="primary" :disabled="!dirty" :loading="saving" @click="save">
        {{ t('roles.permissions.save') }}
      </ElButton>
    </div>
  </div>
</template>

<style scoped lang="scss">
.role-permissions {
  display: flex;
  flex-direction: column;
  gap: 16px;

  &__all {
    margin: 0;
    font-size: 14px;
    line-height: 22px;
    color: var(--ap-text-primary);
  }

  &__group {
    margin: 0 0 4px;
    font-size: 13px;
    font-weight: 600;
    line-height: 20px;
    color: var(--ap-text-secondary);
  }

  &__items {
    display: grid;
    grid-template-columns: repeat(auto-fill, minmax(220px, 1fr));
    column-gap: 16px;

    :deep(.el-checkbox) {
      margin-right: 0;
    }
  }

  // 只读时复选框只用来显示勾选状态，文字保持正常颜色；编辑时置灰的才表示「不能勾」
  &.is-readonly :deep(.el-checkbox.is-disabled) {
    cursor: default;

    .el-checkbox__input,
    .el-checkbox__inner {
      cursor: default;
    }

    .el-checkbox__label {
      color: var(--ap-text-primary);
    }
  }

  &__footer {
    display: flex;
    gap: 8px;
    justify-content: flex-end;
    padding-top: 12px;
    border-top: 1px solid var(--ap-border-color);
  }
}
</style>
