<script setup lang="ts">
import { Can, useCan } from '@agent-platform/auth';
import { Plus } from '@element-plus/icons-vue';
import { ElButton, ElMessage, vLoading } from 'element-plus';
import { computed, reactive, ref, shallowRef } from 'vue';
import { useI18n } from 'vue-i18n';
import { deleteGroup, type GroupOut, listGroups } from '@/api/groups';
import { showProblem } from '@/api/problem';
import { confirmThenRun } from '@/components/common/confirm';
import EmptyState from '@/components/common/EmptyState.vue';
import PageHeader from '@/components/common/PageHeader.vue';
import { useLatestLoad } from '@/composables/useLatestLoad';
import GroupFormDialog from './groups/GroupFormDialog.vue';
import GroupMembers from './groups/GroupMembers.vue';
import { type GroupCommand, pickSelectedGroup } from './groups/groupRules';
import GroupTree from './groups/GroupTree.vue';

/**
 * 部门页：左侧部门树（筛选、节点操作），右侧选中部门的成员表。
 * 部门列表在这里维护一份，传给树和上级选择器；增删改、成员变动后整体刷新（直属成员数决定能否删除）。
 */
defineOptions({ name: 'IamGroupsView' });

const { t } = useI18n();
const { has } = useCan();
const groups = shallowRef<GroupOut[]>([]);
// 连续刷新时只认最后一次；首次加载失败由空态显示「加载失败」，已有数据时提示，列表保持原样
const load = useLatestLoad({
  onError: (error) => {
    if (groups.value.length > 0) {
      showProblem(error);
    }
  },
});
const selectedId = ref('');
const form = reactive<{ visible: boolean; group?: GroupOut; parentId: string }>({
  visible: false,
  group: undefined,
  parentId: '',
});

const selected = computed(() => groups.value.find((group) => group.id === selectedId.value));
const canManage = computed(() => has('iam.group.manage'));
const firstLoad = computed(() => load.loading && groups.value.length === 0);

function reload(): Promise<void> {
  return load.run(listGroups, (next) => {
    groups.value = next;
    selectedId.value = pickSelectedGroup(next, selectedId.value);
  });
}

function openCreate(parentId = ''): void {
  form.group = undefined;
  form.parentId = parentId;
  form.visible = true;
}

function openEdit(group: GroupOut): void {
  form.group = group;
  form.parentId = '';
  form.visible = true;
}

async function onSaved(group: GroupOut): Promise<void> {
  selectedId.value = group.id;
  await reload();
}

async function removeGroup(group: GroupOut): Promise<void> {
  await deleteGroup(group.id);
  ElMessage.success(t('groups.deleted'));
  await reload();
}

/** 删除确认（菜单项里放不了 ConfirmAction）：确认后保持弹框并显示加载，完成后关闭 */
function confirmDelete(group: GroupOut): Promise<void> {
  const options = {
    title: t('groups.deleteTitle'),
    message: t('groups.deleteConfirm', { name: group.name }),
    confirmText: t('groups.delete'),
    danger: true,
  };
  return confirmThenRun(options, () => removeGroup(group));
}

function onCommand(command: GroupCommand, group: GroupOut): void {
  if (command === 'createChild') {
    openCreate(group.id);
  } else if (command === 'edit') {
    openEdit(group);
  } else {
    void confirmDelete(group);
  }
}

void reload();
</script>

<template>
  <div class="groups-view">
    <PageHeader :title="t('menus.groups')">
      <template #actions>
        <Can perm="iam.group.manage">
          <ElButton type="primary" :icon="Plus" @click="openCreate()">
            {{ t('groups.create') }}
          </ElButton>
        </Can>
      </template>
    </PageHeader>
    <div v-if="firstLoad" v-loading="true" class="groups-view__placeholder" />
    <EmptyState v-else-if="load.failed && groups.length === 0" :text="t('common.loadFailed')">
      <ElButton link type="primary" @click="reload">{{ t('common.retry') }}</ElButton>
    </EmptyState>
    <EmptyState v-else-if="groups.length === 0" :text="t('groups.empty')">
      <template v-if="canManage" #default>
        <ElButton type="primary" :icon="Plus" @click="openCreate()">
          {{ t('groups.create') }}
        </ElButton>
      </template>
    </EmptyState>
    <div v-else class="groups-view__body">
      <aside class="groups-view__panel groups-view__tree">
        <GroupTree v-model="selectedId" :groups="groups" @command="onCommand" />
      </aside>
      <section class="groups-view__panel groups-view__members">
        <GroupMembers v-if="selected" :group="selected" :groups="groups" @changed="reload" />
      </section>
    </div>
    <GroupFormDialog
      v-if="canManage"
      v-model="form.visible"
      :groups="groups"
      :group="form.group"
      :parent-id="form.parentId"
      @saved="onSaved"
    />
  </div>
</template>

<style scoped lang="scss">
.groups-view {
  &__placeholder {
    min-height: 240px;
  }

  &__body {
    display: grid;
    grid-template-columns: 280px minmax(0, 1fr);
    gap: 16px;
    align-items: start;
  }

  &__panel {
    min-width: 0;
    padding: 16px;
    background: var(--ap-bg-surface);
    border: 1px solid var(--ap-border-color);
    border-radius: 8px;
  }

  &__tree {
    position: sticky;
    top: 0;
    display: flex;
    flex-direction: column;
    max-height: calc(100vh - 160px);
  }
}
</style>
