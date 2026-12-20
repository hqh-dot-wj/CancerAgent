<script setup lang="ts">
import { ElTreeSelect } from 'element-plus';
import { computed, onMounted, ref, shallowRef } from 'vue';
import { useI18n } from 'vue-i18n';
import { type GroupOut, listGroups } from '@/api/groups';
import { buildGroupTree, subtreeIds } from './groupTree';

defineOptions({ name: 'GroupTreeSelect' });

/**
 * 选部门（树形）。v-model 始终是部门 id 数组：单选时最多一个元素，空数组表示没选（作上级时即顶层）。
 * 不传 groups 时自己拉全部部门（要 iam.group.read）；部门页传入自己维护的列表，增删改后保持一致。
 */
const props = withDefaults(
  defineProps<{
    groups?: GroupOut[];
    multiple?: boolean;
    /** 这些部门及其全部下级不可选，如移动部门时的自身 */
    excludeSubtreeOf?: string[];
    placeholder?: string;
    /** 读屏读到的名称，默认同 placeholder；放在表单项里、placeholder 不是字段名时（如「无」）传字段标签 */
    ariaLabel?: string;
    disabled?: boolean;
    clearable?: boolean;
  }>(),
  {
    groups: undefined,
    multiple: false,
    excludeSubtreeOf: () => [],
    placeholder: undefined,
    ariaLabel: undefined,
    disabled: false,
    clearable: true,
  },
);

const model = defineModel<string[]>({ required: true });

/** 多选时输入框里最多直接显示几个标签，其余收进「+N」 */
const MAX_VISIBLE_TAGS = 3;
const TREE_PROPS = { label: 'label', children: 'children', disabled: 'disabled' };

const { t } = useI18n();
const loaded = shallowRef<GroupOut[]>([]);
const failed = ref(false);

const source = computed(() => props.groups ?? loaded.value);
const disabledIds = computed(
  () => new Set(props.excludeSubtreeOf.flatMap((id) => [...subtreeIds(source.value, id)])),
);
const tree = computed(() => buildGroupTree(source.value, disabledIds.value));
const expandedKeys = computed(() => tree.value.map((node) => node.value));

const selection = computed<string | string[]>({
  get: () => (props.multiple ? model.value : (model.value[0] ?? '')),
  set: (value) => {
    const ids = Array.isArray(value) ? value : value ? [value] : [];
    model.value = ids.filter((id): id is string => typeof id === 'string' && id !== '');
  },
});

const placeholderText = computed(() => props.placeholder ?? t('iam.subject.types.group'));
const ariaLabelText = computed(() => props.ariaLabel ?? placeholderText.value);
const emptyText = computed(() =>
  failed.value ? t('common.loadFailed') : t('iam.groupTree.empty'),
);

onMounted(async () => {
  if (props.groups) {
    return;
  }
  try {
    loaded.value = await listGroups();
  } catch {
    failed.value = true;
  }
});
</script>

<template>
  <ElTreeSelect
    v-model="selection"
    class="group-tree-select"
    node-key="value"
    check-strictly
    filterable
    collapse-tags
    collapse-tags-tooltip
    :data="tree"
    :props="TREE_PROPS"
    :multiple="multiple"
    :show-checkbox="multiple"
    :check-on-click-node="multiple"
    :render-after-expand="false"
    :default-expanded-keys="expandedKeys"
    :max-collapse-tags="MAX_VISIBLE_TAGS"
    :clearable="clearable"
    :disabled="disabled"
    :placeholder="placeholderText"
    :aria-label="ariaLabelText"
    :empty-text="emptyText"
    :no-data-text="emptyText"
  />
</template>

<style scoped lang="scss">
.group-tree-select {
  width: 100%;
}
</style>
