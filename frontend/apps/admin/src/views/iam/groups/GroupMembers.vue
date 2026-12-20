<script setup lang="ts">
import { Plus, Search } from '@element-plus/icons-vue';
import { ElButton, ElInput, ElMessage, ElSwitch, ElTableColumn } from 'element-plus';
import { computed, reactive, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { type GroupOut, listGroupMembers, type MemberOut, removeGroupMember } from '@/api/groups';
import ConfirmAction from '@/components/common/ConfirmAction.vue';
import CursorTable from '@/components/common/CursorTable.vue';
import FilterBar from '@/components/common/FilterBar.vue';
import StatusTag from '@/components/common/StatusTag.vue';
import type { StatusTone } from '@/components/common/types';
import { groupPath } from '@/components/iam/groupTree';
import { useCursorList } from '@/composables/useCursorList';
import { useDebounced } from '@/composables/useDebounced';
import { useSessionStore } from '@/stores/session';
import GroupMembersAddDialog from './GroupMembersAddDialog.vue';

defineOptions({ name: 'GroupMembers' });

/**
 * 右侧成员表：选中部门的成员，可按姓名或用户名搜索、含下级部门。
 * 「含下级部门」时列表里有下级部门的成员，而后端只能移出直属成员，这时不提供移除；
 * 自己那一行也不提供移除（后端不允许调整自己的部门）。
 */
const props = defineProps<{
  group: GroupOut;
  /** 全部部门，用来显示选中部门的完整路径 */
  groups: GroupOut[];
}>();

const emit = defineEmits<{
  /** 成员有增减，直属成员数变了 */
  changed: [];
}>();

const STATUS_TONES: Record<MemberOut['status'], StatusTone> = {
  active: 'success',
  disabled: 'info',
};

const { t } = useI18n();
const session = useSessionStore();
const filters = reactive({ q: '', includeDescendants: false });
const adding = ref(false);

const list = useCursorList((cursor) =>
  listGroupMembers(props.group.id, {
    q: filters.q.trim(),
    include_descendants: filters.includeDescendants,
    cursor,
  }),
);
// 关键词停止输入一会儿再查；查询时直接读 filters.q
const search = useDebounced(() => void list.reset());

const path = computed(() => groupPath(props.groups, props.group.id) || props.group.name);
const myId = computed(() => session.me?.user.id ?? '');
const canAdd = computed(() => session.has('iam.group.manage') && session.has('iam.directory.read'));
const canRemove = computed(() => session.has('iam.group.manage') && !filters.includeDescendants);

// 分开监听 id 和开关：父组件刷新部门列表时 group 换成同 id 的新对象，不能因此回到第一页
watch([() => props.group.id, () => filters.includeDescendants], () => {
  search.cancel();
  void list.reset();
});

watch(
  () => filters.q,
  () => search.schedule(),
);

// ElTableColumn 的插槽 row 是 any（DefaultRow），这里按字段取值，不把整行当作 MemberOut 传；
// ElTableColumn 还会拿空对象 {} 试渲染一次插槽，所以状态可能是 undefined
function statusTone(status: MemberOut['status'] | undefined): StatusTone {
  return status ? STATUS_TONES[status] : 'info';
}

function statusLabel(status: MemberOut['status'] | undefined): string {
  return status ? t(`groups.members.status.${status}`) : '';
}

async function remove(userId: string): Promise<void> {
  await removeGroupMember(props.group.id, userId);
  ElMessage.success(t('groups.members.removed'));
  emit('changed');
  await list.reload();
}

function onAdded(): void {
  emit('changed');
  void list.reset();
}
</script>

<template>
  <div class="group-members">
    <h2 class="group-members__title">{{ path }}</h2>
    <FilterBar>
      <ElInput
        v-model="filters.q"
        :placeholder="t('groups.members.search')"
        :aria-label="t('groups.members.search')"
        :prefix-icon="Search"
        clearable
      />
      <ElSwitch
        v-model="filters.includeDescendants"
        :active-text="t('groups.members.descendants')"
        :aria-label="t('groups.members.descendants')"
      />
      <template v-if="canAdd" #actions>
        <ElButton type="primary" :icon="Plus" @click="adding = true">
          {{ t('groups.members.add') }}
        </ElButton>
      </template>
    </FilterBar>
    <CursorTable :list="list" :empty-text="t('groups.members.empty')" row-key="id">
      <ElTableColumn
        prop="display_name"
        :label="t('groups.members.columns.name')"
        min-width="160"
      />
      <ElTableColumn
        prop="username"
        :label="t('groups.members.columns.username')"
        min-width="160"
      />
      <ElTableColumn :label="t('groups.members.columns.status')" width="120">
        <template #default="{ row }">
          <StatusTag :tone="statusTone(row.status)" :label="statusLabel(row.status)" />
        </template>
      </ElTableColumn>
      <ElTableColumn v-if="canRemove" :label="t('groups.members.columns.actions')" width="100">
        <template #default="{ row }">
          <ConfirmAction
            v-if="row.id !== myId"
            link
            type="danger"
            :label="t('groups.members.remove')"
            :title="t('groups.members.removeTitle')"
            :message="
              t('groups.members.removeConfirm', { name: row.display_name, group: group.name })
            "
            @confirm="remove(row.id)"
          />
        </template>
      </ElTableColumn>
    </CursorTable>
    <GroupMembersAddDialog v-if="canAdd" v-model="adding" :group-id="group.id" @added="onAdded" />
  </div>
</template>

<style scoped lang="scss">
.group-members {
  min-width: 0;

  &__title {
    margin: 0 0 12px;
    overflow: hidden;
    text-overflow: ellipsis;
    font-size: 15px;
    font-weight: 600;
    line-height: 32px;
    color: var(--ap-text-primary);
    white-space: nowrap;
  }
}
</style>
