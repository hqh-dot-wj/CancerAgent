<script setup lang="ts">
import { EMPTY_VALUE, formatDateTime } from '@agent-platform/shared';
import { Plus } from '@element-plus/icons-vue';
import { ElButton, ElMessage, ElTable, ElTableColumn, vLoading } from 'element-plus';
import { computed, ref, shallowRef, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import type { SubjectOut } from '@/api/directory';
import { type BindingOut, listRoleBindings, removeRoleBinding, type RoleOut } from '@/api/roles';
import ConfirmAction from '@/components/common/ConfirmAction.vue';
import EmptyState from '@/components/common/EmptyState.vue';
import SubjectLabel from '@/components/iam/SubjectLabel.vue';
import { subjectKey } from '@/components/iam/subject';
import { useLatestLoad } from '@/composables/useLatestLoad';
import { useSessionStore } from '@/stores/session';
import RoleBindingAddDialog from './RoleBindingAddDialog.vue';
import {
  actorOf,
  bindingInput,
  canAddRoleMembers,
  canAssignRole,
  isSelfSubject,
  removalMessageKey,
} from './roleRules';

defineOptions({ name: 'RoleBindings' });

/**
 * 「成员」页签：直接分配了这个角色的用户和部门（接口一次返回全部，不分页）。
 * 能分配这个角色（iam.role.assign + 防提权；超级管理员角色只有超级管理员）时可以移除，
 * 再有 iam.directory.read 时可以添加；自己那一行不提供移除。
 */
const props = defineProps<{
  role: RoleOut;
}>();

const emit = defineEmits<{
  /** 分配情况变了，页面据此刷新角色列表里的人数 */
  changed: [];
}>();

const { t } = useI18n();
const session = useSessionStore();
const bindings = shallowRef<BindingOut[]>([]);
// 切换角色时先发的请求后回来，丢掉
const load = useLatestLoad();
const adding = ref(false);

const actor = computed(() => actorOf(session));
const canRemove = computed(() => canAssignRole(props.role, actor.value));
const canAdd = computed(() => canAddRoleMembers(props.role, actor.value));

function reload(): Promise<void> {
  return load.run(
    (signal) => listRoleBindings(props.role.id, signal),
    (result) => {
      bindings.value = result;
    },
  );
}

// 详情区不随角色重建（停留在当前页签），换了角色就重新加载
watch(
  () => props.role.id,
  () => {
    bindings.value = [];
    void reload();
  },
  { immediate: true },
);

// 用户和部门的 id 可能相同，行键带上主体类型
function rowKey(row: Partial<BindingOut>): string {
  return row.subject ? subjectKey(row.subject) : '';
}

// ElTableColumn 的插槽 row 是 any（DefaultRow），还会拿空对象 {} 试渲染一次，下面的函数都容许 undefined
function removable(subject: SubjectOut | undefined): boolean {
  return subject !== undefined && !isSelfSubject(subject, actor.value);
}

function removeMessage(subject: SubjectOut | undefined): string {
  if (!subject) {
    return '';
  }
  return t(removalMessageKey(props.role, subject), { name: subject.name, role: props.role.name });
}

async function remove(subject: SubjectOut): Promise<void> {
  const input = bindingInput(subject);
  if (!input) {
    return;
  }
  await removeRoleBinding(props.role.id, input);
  ElMessage.success(t('roles.members.removed'));
  emit('changed');
  await reload();
}

function onAdded(): void {
  emit('changed');
  void reload();
}
</script>

<template>
  <div class="role-bindings">
    <div v-if="canAdd" class="role-bindings__toolbar">
      <ElButton type="primary" :icon="Plus" @click="adding = true">
        {{ t('roles.members.add') }}
      </ElButton>
    </div>
    <ElTable v-loading="load.loading" :data="bindings" :row-key="rowKey">
      <ElTableColumn :label="t('roles.members.columns.subject')" min-width="240">
        <template #default="{ row }">
          <SubjectLabel v-if="row.subject" :subject="row.subject" />
        </template>
      </ElTableColumn>
      <ElTableColumn :label="t('roles.members.columns.grantedBy')" min-width="140">
        <template #default="{ row }">{{ row.granted_by?.display_name ?? EMPTY_VALUE }}</template>
      </ElTableColumn>
      <ElTableColumn :label="t('roles.members.columns.grantedAt')" min-width="180">
        <template #default="{ row }">{{ formatDateTime(row.granted_at) }}</template>
      </ElTableColumn>
      <ElTableColumn
        v-if="canRemove"
        :label="t('roles.members.columns.actions')"
        width="96"
        align="right"
      >
        <template #default="{ row }">
          <ConfirmAction
            v-if="removable(row.subject)"
            :label="t('roles.members.remove')"
            :title="t('roles.members.removeTitle')"
            :message="removeMessage(row.subject)"
            type="danger"
            link
            @confirm="remove(row.subject)"
          />
        </template>
      </ElTableColumn>
      <template #empty>
        <EmptyState v-if="load.failed" :text="t('common.loadFailed')">
          <ElButton link type="primary" @click="reload">{{ t('common.retry') }}</ElButton>
        </EmptyState>
        <EmptyState v-else :text="t('roles.members.empty')" />
      </template>
    </ElTable>
    <RoleBindingAddDialog
      v-if="canAdd"
      v-model="adding"
      :role="role"
      :bindings="bindings"
      @added="onAdded"
    />
  </div>
</template>

<style scoped lang="scss">
.role-bindings {
  &__toolbar {
    display: flex;
    justify-content: flex-end;
    margin-bottom: 12px;
  }
}
</style>
