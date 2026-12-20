<script setup lang="ts">
import { Can, useCan } from '@agent-platform/auth';
import { ElButton, ElMessage } from 'element-plus';
import { computed, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import type { GroupOut } from '@/api/groups';
import { showProblem } from '@/api/problem';
import { updateUser, type UserOut } from '@/api/users';
import EmptyState from '@/components/common/EmptyState.vue';
import GroupTreeSelect from '@/components/iam/GroupTreeSelect.vue';
import { groupPath } from '@/components/iam/groupTree';
import { sameIds } from './userForm';

/**
 * 部门页签：直属部门显示完整路径；编辑时多选、整体替换（PATCH group_ids）。
 * editable 由调用方按账号规则给出（不能改自己的部门）；选部门还要能读部门树。
 */
const props = defineProps<{
  user: UserOut;
  groups: GroupOut[];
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

const currentIds = computed(() => props.user.groups.map((group) => group.id));
// 没有部门列表（无权限或没拉到）时退回直属部门名
const paths = computed(() =>
  props.user.groups.map((group) => ({
    id: group.id,
    path: groupPath(props.groups, group.id) || group.name,
  })),
);
const canEdit = computed(() => props.editable && has('iam.group.read'));

function startEdit(): void {
  draft.value = [...currentIds.value];
  editing.value = true;
}

async function save(): Promise<void> {
  if (sameIds(draft.value, currentIds.value)) {
    editing.value = false;
    return;
  }
  saving.value = true;
  try {
    emit('changed', await updateUser(props.user.id, { group_ids: draft.value }));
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
  <div class="user-groups">
    <template v-if="editing">
      <GroupTreeSelect v-model="draft" :groups="groups" multiple />
      <div class="user-groups__actions">
        <ElButton @click="editing = false">{{ t('common.cancel') }}</ElButton>
        <ElButton type="primary" :loading="saving" @click="save">{{ t('users.save') }}</ElButton>
      </div>
    </template>
    <template v-else>
      <Can perm="iam.user.update">
        <div v-if="canEdit" class="user-groups__toolbar">
          <ElButton @click="startEdit">{{ t('users.edit') }}</ElButton>
        </div>
      </Can>
      <ul v-if="paths.length > 0" class="user-groups__list">
        <li v-for="item in paths" :key="item.id" class="user-groups__item">{{ item.path }}</li>
      </ul>
      <EmptyState v-else :text="t('users.groupsEmpty')" />
    </template>
  </div>
</template>

<style scoped lang="scss">
.user-groups {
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

  &__list {
    padding: 0;
    margin: 0;
    list-style: none;
    border: 1px solid var(--ap-border-color);
    border-radius: 6px;
  }

  &__item {
    padding: 10px 12px;
    color: var(--ap-text-primary);

    & + & {
      border-top: 1px solid var(--ap-border-color);
    }
  }
}
</style>
