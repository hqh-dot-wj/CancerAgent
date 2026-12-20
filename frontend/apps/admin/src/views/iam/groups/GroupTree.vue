<script setup lang="ts">
import { Can } from '@agent-platform/auth';
import { Search } from '@element-plus/icons-vue';
import { ElInput, ElTree, type TreeInstance, type TreeNodeData } from 'element-plus';
import { computed, nextTick, reactive, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import type { GroupOut } from '@/api/groups';
import { buildGroupTree } from '@/components/iam/groupTree';
import GroupNodeActions from './GroupNodeActions.vue';
import { ancestorIds, type GroupCommand, isGroupDeletable, matchesGroupName } from './groupRules';

defineOptions({ name: 'GroupTree' });

/**
 * 左侧部门树：按名称筛选、单击选中；有 iam.group.manage 时每个节点带「更多操作」菜单。
 * 部门列表刷新后 ElTree 会重建节点，所以展开状态自己记着，重建后按它恢复。
 */
const props = defineProps<{
  groups: GroupOut[];
}>();

/** 选中的部门 id */
const selected = defineModel<string>({ required: true });

const emit = defineEmits<{
  command: [command: GroupCommand, group: GroupOut];
}>();

const TREE_PROPS = { label: 'label', children: 'children' };

const { t } = useI18n();
const treeRef = ref<TreeInstance>();
const keyword = ref('');
const expanded = reactive(new Set<string>());

const tree = computed(() => buildGroupTree(props.groups));
const byId = computed(() => new Map(props.groups.map((group) => [group.id, group])));
const expandedKeys = computed(() => [...expanded]);

function idOf(data: TreeNodeData): string {
  return String(data.value ?? '');
}

function filterNode(value: unknown, data: TreeNodeData): boolean {
  return matchesGroupName(String(value ?? ''), String(data.label ?? ''));
}

function deletable(data: TreeNodeData): boolean {
  return isGroupDeletable(props.groups, idOf(data));
}

function onCommand(command: GroupCommand, data: TreeNodeData): void {
  const group = byId.value.get(idOf(data));
  if (group) {
    emit('command', command, group);
  }
}

function onNodeClick(data: TreeNodeData): void {
  selected.value = idOf(data);
}

function onExpand(data: TreeNodeData): void {
  expanded.add(idOf(data));
}

function onCollapse(data: TreeNodeData): void {
  expanded.delete(idOf(data));
}

// 第一次拿到部门时展开全部顶层部门
watch(
  tree,
  (nodes) => {
    if (expanded.size === 0) {
      nodes.forEach((node) => expanded.add(node.value));
    }
  },
  { immediate: true },
);

// 选中的部门（如刚新建的子部门）所在的上级都要展开
watch(
  [selected, () => props.groups],
  ([id]) => ancestorIds(props.groups, id).forEach((ancestor) => expanded.add(ancestor)),
  { immediate: true },
);

watch(keyword, (value) => treeRef.value?.filter(value));

// 树重建后筛选状态会丢，重新应用
watch(tree, async () => {
  await nextTick();
  if (keyword.value) {
    treeRef.value?.filter(keyword.value);
  }
});
</script>

<template>
  <div class="group-tree">
    <ElInput
      v-model="keyword"
      class="group-tree__search"
      :placeholder="t('groups.search')"
      :aria-label="t('groups.search')"
      :prefix-icon="Search"
      clearable
    />
    <ElTree
      ref="treeRef"
      class="group-tree__tree"
      node-key="value"
      highlight-current
      :data="tree"
      :props="TREE_PROPS"
      :expand-on-click-node="false"
      :current-node-key="selected"
      :default-expanded-keys="expandedKeys"
      :filter-node-method="filterNode"
      :empty-text="t('groups.noMatch')"
      @node-click="onNodeClick"
      @node-expand="onExpand"
      @node-collapse="onCollapse"
    >
      <template #default="{ data }">
        <span class="group-tree__node">
          <span class="group-tree__label" :title="data.label">{{ data.label }}</span>
          <Can perm="iam.group.manage">
            <GroupNodeActions
              class="group-tree__actions"
              :deletable="deletable(data)"
              @command="onCommand($event, data)"
            />
          </Can>
        </span>
      </template>
    </ElTree>
  </div>
</template>

<style scoped lang="scss">
.group-tree {
  display: flex;
  flex-direction: column;
  gap: 12px;
  min-height: 0;

  &__tree {
    --el-tree-node-content-height: 32px;

    flex: 1;
    min-height: 0;
    overflow: auto;
    background: transparent;
  }

  &__node {
    display: flex;
    flex: 1;
    gap: 4px;
    align-items: center;
    justify-content: space-between;
    min-width: 0;
    padding-right: 4px;
  }

  &__label {
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  &__actions {
    flex: none;
    opacity: 0;
  }

  // 「更多操作」只在悬停、选中、键盘聚焦或菜单展开时显示，平时不占视觉
  :deep(.el-tree-node__content:hover) .group-tree__actions,
  :deep(.el-tree-node.is-current > .el-tree-node__content) .group-tree__actions,
  &__actions:focus-within,
  &__actions.is-open {
    opacity: 1;
  }
}
</style>
