<script setup lang="ts">
import { ArrowDown, CircleClose } from '@element-plus/icons-vue';
import { ElIcon, ElPopover, useFormDisabled } from 'element-plus';
import { computed, nextTick, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import type { ScopeVariable } from '../dsl/scope';
import type { Graph, Ref as VarRef, VarType } from '../dsl/types';
import { useNodeNames } from './labels';
import VariablePicker from './VariablePicker.vue';
import { pickableVariables, refKey } from './variableOptions';
import { useVariableScope } from './variableScope';

/**
 * 选一个变量（值只能是引用的位置：资料、结束节点的取值……）。显示成「节点名 / 输出名」，
 * 点开是变量选择器，只列 nodeId 这个节点能引用的、types 里的类型（不给时不按类型过滤）、
 * accept 认可的（不给时不筛）；可以清除。
 * 所选的变量不在候选里时（节点删了、不在上游、类型不对）照样显示，控件标红，悬停显示原文。
 * 不给 disabled 时跟着所在 ElForm 的 disabled，同 Element Plus 的控件。
 * 弹层只在打开时渲染（persistent=false，选择器 v-if）：条件、赋值的行多时，每行常驻一份变量列表太重。
 */
defineOptions({ name: 'VariableSelect' });

const props = withDefaults(
  defineProps<{
    modelValue: VarRef | null;
    graph: Graph;
    nodeId: string;
    types?: readonly VarType[];
    accept?: (variable: ScopeVariable) => boolean;
    placeholder?: string;
    ariaLabel?: string;
    disabled?: boolean;
  }>(),
  {
    types: undefined,
    accept: undefined,
    placeholder: '',
    ariaLabel: undefined,
    disabled: undefined,
  },
);

const emit = defineEmits<{ 'update:modelValue': [value: VarRef | null] }>();

const PICKER_WIDTH = 280;

const { t } = useI18n();
const names = useNodeNames();
const isDisabled = useFormDisabled();
const scope = useVariableScope();
const open = ref(false);
const picker = ref<InstanceType<typeof VariablePicker>>();

const current = computed(() => props.modelValue?.ref ?? null);
const raw = computed(() => (current.value ? refKey(...current.value) : ''));
const label = computed(() => {
  if (!current.value) {
    return '';
  }
  const [namespace, name] = current.value;
  return `${names.sourceName(props.graph, namespace)} / ${name}`;
});

const candidates = computed(() => {
  const found = pickableVariables(scope(props.graph, props.nodeId), {
    types: props.types,
    accept: props.accept,
  });
  return new Set(found.map((item) => refKey(item.namespace, item.name)));
});
const invalid = computed(() => raw.value !== '' && !candidates.value.has(raw.value));

watch(open, async (value) => {
  if (value) {
    await nextTick();
    picker.value?.focus();
  }
});

watch(isDisabled, (disabled) => {
  if (disabled) {
    open.value = false;
  }
});

function pick(variable: ScopeVariable): void {
  emit('update:modelValue', { ref: [variable.namespace, variable.name] });
  open.value = false;
}

function clear(): void {
  emit('update:modelValue', null);
}
</script>

<template>
  <div class="variable-select" :class="{ 'is-disabled': isDisabled, 'is-invalid': invalid }">
    <ElPopover
      v-model:visible="open"
      trigger="click"
      placement="bottom-start"
      :width="PICKER_WIDTH"
      :disabled="isDisabled"
      :persistent="false"
    >
      <template #reference>
        <button
          type="button"
          class="variable-select__trigger"
          :disabled="isDisabled"
          :aria-label="ariaLabel ?? placeholder"
          :title="invalid ? raw : undefined"
        >
          <span v-if="current" class="variable-select__value">{{ label }}</span>
          <span v-else class="variable-select__placeholder">{{ placeholder }}</span>
        </button>
      </template>
      <VariablePicker
        v-if="open"
        ref="picker"
        :graph="graph"
        :node-id="nodeId"
        :types="types"
        :accept="accept"
        @pick="pick"
        @close="open = false"
      />
    </ElPopover>
    <button
      v-if="current && !isDisabled"
      type="button"
      class="variable-select__icon is-clear"
      :aria-label="t('agentNodes.values.clear')"
      :title="t('agentNodes.values.clear')"
      @click="clear"
    >
      <ElIcon><CircleClose /></ElIcon>
    </button>
    <ElIcon v-else class="variable-select__icon"><ArrowDown /></ElIcon>
  </div>
</template>

<style scoped lang="scss">
.variable-select {
  --variable-select-border: var(--el-border-color);

  position: relative;
  width: 100%;

  &.is-invalid {
    --variable-select-border: var(--el-color-danger);
  }

  &__trigger {
    display: flex;
    align-items: center;
    width: 100%;
    min-height: 32px;
    padding: 0 30px 0 11px;
    font: inherit;
    font-size: 14px;
    line-height: 22px;
    color: var(--el-text-color-regular);
    text-align: left;
    cursor: pointer;
    background: var(--el-fill-color-blank);
    border: none;
    border-radius: var(--el-border-radius-base);
    box-shadow: 0 0 0 1px var(--variable-select-border) inset;
    transition: box-shadow var(--el-transition-duration);

    &:hover {
      box-shadow: 0 0 0 1px var(--el-border-color-hover) inset;
    }

    &:focus-visible {
      outline: none;
      box-shadow: 0 0 0 1px var(--el-color-primary) inset;
    }

    &:disabled {
      color: var(--el-disabled-text-color);
      cursor: not-allowed;
      background: var(--el-disabled-bg-color);
      box-shadow: 0 0 0 1px var(--el-disabled-border-color) inset;
    }
  }

  &__value,
  &__placeholder {
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  &__placeholder {
    color: var(--el-text-color-placeholder);
  }

  &__icon {
    position: absolute;
    top: 50%;
    right: 8px;
    display: inline-flex;
    padding: 0;
    color: var(--el-text-color-placeholder);
    pointer-events: none;
    background: none;
    border: none;
    transform: translateY(-50%);

    &.is-clear {
      pointer-events: auto;
      cursor: pointer;

      &:hover {
        color: var(--el-text-color-secondary);
      }
    }
  }
}

// 字段下有问题时边框跟着变色（IssueFormItem 改的是 --el-color-danger）
.el-form-item.is-error .variable-select {
  --variable-select-border: var(--el-color-danger);
}
</style>
