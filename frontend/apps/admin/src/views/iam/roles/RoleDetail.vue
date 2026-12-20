<script setup lang="ts">
import { ElButton, ElMessage, ElTabPane, ElTabs } from 'element-plus';
import { computed, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import { deleteRole, type PermissionOut, type RoleOut } from '@/api/roles';
import ConfirmAction from '@/components/common/ConfirmAction.vue';
import { useSessionStore } from '@/stores/session';
import RoleBindings from './RoleBindings.vue';
import RolePermissions from './RolePermissions.vue';
import { actorOf, canManageRole, roleUsage } from './roleRules';

defineOptions({ name: 'RoleDetail' });

/**
 * 右侧角色详情：名称、描述，能管理这个角色时有编辑 / 删除（系统角色、超出自己权限的角色没有）；
 * 下面是「权限」「成员」两个页签，切换角色时停留在当前页签。
 */
const props = defineProps<{
  role: RoleOut;
  catalog: PermissionOut[];
}>();

const emit = defineEmits<{
  edit: [];
  deleted: [];
  /** 角色或它的分配情况变了；保存权限时带上新的角色 */
  changed: [role?: RoleOut];
}>();

const { t, locale } = useI18n();
const session = useSessionStore();
const tab = ref('permissions');

const manageable = computed(() => canManageRole(props.role, actorOf(session)));

/** 删除确认写明影响：已分配时「已分配给 3 人、1 个部门，删除后他们将失去这些权限」 */
const deleteMessage = computed(() => {
  const { name } = props.role;
  const parts = roleUsage(props.role).map((part) => t(part.key, part.count));
  if (parts.length === 0) {
    return t('roles.deleteConfirm', { name });
  }
  const list = new Intl.ListFormat(locale.value, { type: 'conjunction', style: 'narrow' });
  return t('roles.deleteConfirmAssigned', { name, usage: list.format(parts) });
});

async function remove(): Promise<void> {
  await deleteRole(props.role.id);
  ElMessage.success(t('roles.deleted'));
  emit('deleted');
}
</script>

<template>
  <div class="role-detail">
    <header class="role-detail__header">
      <div class="role-detail__heading">
        <h2 class="role-detail__name">{{ role.name }}</h2>
        <p v-if="role.description" class="role-detail__description">{{ role.description }}</p>
      </div>
      <div v-if="manageable" class="role-detail__actions">
        <ElButton @click="emit('edit')">{{ t('roles.edit') }}</ElButton>
        <ConfirmAction
          :label="t('roles.delete')"
          :title="t('roles.deleteTitle')"
          :message="deleteMessage"
          type="danger"
          plain
          @confirm="remove"
        />
      </div>
    </header>
    <ElTabs v-model="tab">
      <ElTabPane :label="t('roles.tabs.permissions')" name="permissions">
        <RolePermissions
          :role="role"
          :catalog="catalog"
          :editable="manageable"
          @saved="emit('changed', $event)"
        />
      </ElTabPane>
      <ElTabPane :label="t('roles.tabs.members')" name="members" lazy>
        <RoleBindings :role="role" @changed="emit('changed')" />
      </ElTabPane>
    </ElTabs>
  </div>
</template>

<style scoped lang="scss">
.role-detail {
  &__header {
    display: flex;
    gap: 16px;
    align-items: flex-start;
    justify-content: space-between;
    margin-bottom: 4px;
  }

  &__heading {
    min-width: 0;
  }

  &__name {
    margin: 0;
    font-size: 16px;
    font-weight: 600;
    line-height: 24px;
    color: var(--ap-text-primary);
    overflow-wrap: anywhere;
  }

  &__description {
    margin: 4px 0 0;
    font-size: 13px;
    line-height: 20px;
    color: var(--ap-text-secondary);
    overflow-wrap: anywhere;
    white-space: pre-line;
  }

  &__actions {
    display: flex;
    flex: none;
    gap: 8px;

    // ConfirmAction 渲染的按钮与「编辑」并排，去掉 Element Plus 相邻按钮的左外边距
    :deep(.el-button + .el-button) {
      margin-left: 0;
    }
  }
}
</style>
