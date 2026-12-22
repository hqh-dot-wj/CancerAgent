<script setup lang="ts">
import { ElInput, type InputInstance } from 'element-plus';
import { computed, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import EmptyState from '@/components/common/EmptyState.vue';
import type { ScopeVariable } from '../dsl/scope';
import type { Graph, VarType } from '../dsl/types';
import { useNodeNames, varTypeLabelKey } from './labels';
import {
  filterGroups,
  groupVariables,
  pickableVariables,
  refKey,
  type VariableGroup,
} from './variableOptions';
import { useVariableScope } from './variableScope';

/**
 * 变量选择器（admin-agent-v1.md 第 4.5 节）：nodeId 这个节点的配置里能引用的变量，按来源分组，
 * 上游节点按图上的先后排。类型完全相等才列（模板例外：除文件以外都行）；只要可信变量时只有 sys.*。
 * 列表本身，弹出层由调用方给（模板编辑器的 {x} 按钮、输入 {{）。上下键移动、回车选中、Esc 关闭。
 */
defineOptions({ name: 'VariablePicker' });

const props = withDefaults(
  defineProps<{
    graph: Graph;
    nodeId: string;
    types?: readonly VarType[];
    template?: boolean;
    trustedOnly?: boolean;
    /** 再按位置自己的规则筛（同 VariableFilter.accept） */
    accept?: (variable: ScopeVariable) => boolean;
  }>(),
  { types: undefined, template: false, trustedOnly: false, accept: undefined },
);

const emit = defineEmits<{ pick: [variable: ScopeVariable]; close: [] }>();

interface ShownGroup extends VariableGroup {
  title: string;
}

const { t } = useI18n();
const names = useNodeNames();
const keyword = ref('');
const active = ref(0);
const search = ref<InputInstance>();
const scope = useVariableScope();

const variables = computed(() =>
  pickableVariables(scope(props.graph, props.nodeId), {
    types: props.types,
    template: props.template,
    trustedOnly: props.trustedOnly,
    accept: props.accept,
  }),
);

function groupTitle(group: VariableGroup): string {
  if (group.source === 'container') {
    return t('agentCanvas.picker.groups.container');
  }
  return names.sourceName(props.graph, group.nodeId ?? group.source);
}

const groups = computed<ShownGroup[]>(() =>
  groupVariables(variables.value, props.graph).map((group) => ({
    ...group,
    title: groupTitle(group),
  })),
);

const shown = computed(() => filterGroups(groups.value, keyword.value));
const flat = computed(() => shown.value.flatMap((group) => group.items));

watch(keyword, () => {
  active.value = 0;
});

function typeLabel(type: VarType | null): string {
  return type ? t(varTypeLabelKey(type)) : '';
}

function move(step: number): void {
  const count = flat.value.length;
  if (count > 0) {
    active.value = (active.value + step + count) % count;
  }
}

function pickActive(): void {
  const item = flat.value[active.value];
  if (item) {
    emit('pick', item);
  }
}

const KEY_ACTIONS: Readonly<Record<string, () => void>> = {
  ArrowDown: () => move(1),
  ArrowUp: () => move(-1),
  Enter: pickActive,
  Escape: () => emit('close'),
};

function onKeydown(event: KeyboardEvent): void {
  const action = KEY_ACTIONS[event.key];
  if (action) {
    event.preventDefault();
    event.stopPropagation();
    action();
  }
}

defineExpose({
  /** 弹出时把焦点放进搜索框，接着输入就是筛选 */
  focus: () => search.value?.focus(),
});
</script>

<template>
  <div class="variable-picker" @keydown="onKeydown">
    <template v-if="variables.length > 0">
      <ElInput
        ref="search"
        v-model="keyword"
        size="small"
        clearable
        :placeholder="t('agentCanvas.picker.search')"
        :aria-label="t('agentCanvas.picker.search')"
      />
      <div v-if="flat.length > 0" class="variable-picker__list" role="listbox">
        <div
          v-for="group in shown"
          :key="group.key"
          class="variable-picker__group"
          role="group"
          :aria-label="group.title"
        >
          <div class="variable-picker__title">{{ group.title }}</div>
          <button
            v-for="item in group.items"
            :key="refKey(item.namespace, item.name)"
            type="button"
            role="option"
            class="variable-picker__item"
            :class="{ 'is-active': flat.indexOf(item) === active }"
            :aria-selected="flat.indexOf(item) === active"
            @mouseenter="active = flat.indexOf(item)"
            @click="emit('pick', item)"
          >
            <span class="variable-picker__name">{{ item.name }}</span>
            <span class="variable-picker__type">{{ typeLabel(item.type) }}</span>
          </button>
        </div>
      </div>
    </template>
    <EmptyState v-if="flat.length === 0" :text="t('agentCanvas.picker.empty')" />
  </div>
</template>

<style scoped lang="scss">
.variable-picker {
  display: flex;
  flex-direction: column;
  gap: 8px;

  &__list {
    max-height: 280px;
    overflow-y: auto;
  }

  &__group + &__group {
    margin-top: 6px;
  }

  &__title {
    padding: 4px 8px;
    font-size: 12px;
    color: var(--ap-text-secondary);
  }

  &__item {
    display: flex;
    gap: 8px;
    align-items: center;
    justify-content: space-between;
    width: 100%;
    padding: 6px 8px;
    font: inherit;
    color: var(--ap-text-primary);
    text-align: left;
    cursor: pointer;
    background: none;
    border: none;
    border-radius: 4px;

    &.is-active {
      background: var(--el-fill-color-light);
    }
  }

  &__name {
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  &__type {
    flex-shrink: 0;
    font-size: 12px;
    color: var(--ap-text-secondary);
  }
}
</style>
