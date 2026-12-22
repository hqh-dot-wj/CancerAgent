<script setup lang="ts">
import { defaultKeymap, history, historyKeymap } from '@codemirror/commands';
import { Compartment, EditorSelection, type Extension, Transaction } from '@codemirror/state';
import {
  placeholder as cmPlaceholder,
  EditorView,
  keymap,
  type ViewUpdate,
} from '@codemirror/view';
import { ElButton, ElPopover, useFormDisabled } from 'element-plus';
import { computed, nextTick, onBeforeUnmount, onMounted, ref, shallowRef, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { availableVariables, type ScopeVariable } from '../dsl/scope';
import type { Graph } from '../dsl/types';
import { TEMPLATE_MAX_LENGTH } from './bounds';
import { useNodeNames } from './labels';
import { type ChipResolver, placeholderChipsField, setChipResolver } from './templateDecorations';
import {
  braceTrigger,
  editableState,
  externalChange,
  maxLengthFilter,
  minimalChange,
  singleLine,
  type TextRange,
} from './templateExtensions';
import VariablePicker from './VariablePicker.vue';
import { pickableVariables, placeholderText, refKey } from './variableOptions';

/**
 * 模板编辑器（admin-agent-v1.md 第 4.5 节，CodeMirror 6）：值就是模板原文，不求值、不预览。
 * 占位符显示成「节点名 / 输出名」的标签（templateDecorations.ts），不在候选里的标红；
 * 右下角 {x} 按钮或输入 {{ 时弹出变量选择器，选中后插入。单行时回车不换行；超过 maxLength 的输入不接受。
 * 候选是 nodeId 这个节点能引用的、除文件以外的变量；trustedOnly 时只有 sys.*（系统提示词）。
 */
defineOptions({ name: 'TemplateEditor' });

const props = withDefaults(
  defineProps<{
    modelValue: string;
    graph: Graph;
    nodeId: string;
    trustedOnly?: boolean;
    multiline?: boolean;
    placeholder?: string;
    ariaLabel?: string;
    /** 不给时跟着所在 ElForm 的 disabled，同 Element Plus 的控件 */
    disabled?: boolean;
    maxLength?: number;
  }>(),
  {
    trustedOnly: false,
    multiline: false,
    placeholder: '',
    ariaLabel: undefined,
    disabled: undefined,
    maxLength: TEMPLATE_MAX_LENGTH,
  },
);

const emit = defineEmits<{ 'update:modelValue': [value: string] }>();

const PICKER_WIDTH = 280;

const { t } = useI18n();
const names = useNodeNames();
const host = ref<HTMLElement>();
const view = shallowRef<EditorView>();
const picker = ref<InstanceType<typeof VariablePicker>>();
const pickerOpen = ref(false);
/** 选中的变量换掉哪一段：{x} 打开时是当时的选区，输入 {{ 时是这两个花括号 */
let insertRange: TextRange | null = null;
const editable = new Compartment();
const isDisabled = useFormDisabled();

const candidateKeys = computed(() => {
  const found = pickableVariables(availableVariables(props.graph, props.nodeId), {
    template: true,
    trustedOnly: props.trustedOnly,
  });
  return new Set(found.map((item) => refKey(item.namespace, item.name)));
});

const resolver = computed<ChipResolver>(() => {
  const { graph } = props;
  const known = candidateKeys.value;
  return {
    label: (namespace, name) => `${names.sourceName(graph, namespace)} / ${name}`,
    valid: (namespace, name) => known.has(refKey(namespace, name)),
  };
});

function onUpdate(update: ViewUpdate): void {
  const local = update.transactions.some((tr) => tr.docChanged && !tr.annotation(externalChange));
  if (local) {
    emit('update:modelValue', update.state.doc.toString());
  }
}

function openFromBraces(range: TextRange): void {
  if (isDisabled.value) {
    return;
  }
  insertRange = range;
  pickerOpen.value = true;
}

function extensions(): Extension[] {
  return [
    history(),
    props.multiline ? [EditorView.lineWrapping] : singleLine(),
    keymap.of([...defaultKeymap, ...historyKeymap]),
    maxLengthFilter(props.maxLength),
    placeholderChipsField(resolver.value),
    editable.of(editableState(isDisabled.value)),
    props.placeholder ? cmPlaceholder(props.placeholder) : [],
    EditorView.contentAttributes.of({
      'aria-label': props.ariaLabel ?? '',
      'aria-multiline': String(props.multiline),
    }),
    EditorView.updateListener.of(onUpdate),
    braceTrigger(openFromBraces),
  ];
}

onMounted(() => {
  view.value = new EditorView({
    parent: host.value,
    doc: props.modelValue,
    extensions: extensions(),
  });
});

onBeforeUnmount(() => {
  view.value?.destroy();
});

// 外部改了值（重新加载、服务端返回）：只换不同的那一段，不回传、不进撤销历史
watch(
  () => props.modelValue,
  (value) => {
    const current = view.value;
    const change = current ? minimalChange(current.state.doc.toString(), value) : null;
    if (current && change) {
      current.dispatch({
        changes: change,
        annotations: [externalChange.of(true), Transaction.addToHistory.of(false)],
        filter: false,
      });
    }
  },
);

watch(resolver, (next) => view.value?.dispatch({ effects: setChipResolver.of(next) }));

watch(isDisabled, (disabled) => {
  view.value?.dispatch({ effects: editable.reconfigure(editableState(disabled)) });
  if (disabled) {
    pickerOpen.value = false;
  }
});

/** {x} 按钮：弹出层自己开关，这里记下选区 */
function rememberSelection(): void {
  const main = view.value?.state.selection.main;
  insertRange = main ? { from: main.from, to: main.to } : null;
}

watch(pickerOpen, async (open) => {
  if (open) {
    await nextTick();
    picker.value?.focus();
  }
});

function closePicker(): void {
  pickerOpen.value = false;
  view.value?.focus();
}

function pick(variable: ScopeVariable): void {
  const current = view.value;
  if (!current) {
    return;
  }
  const length = current.state.doc.length;
  const range = insertRange ?? { from: length, to: length };
  const from = Math.min(range.from, length);
  const text = placeholderText(variable.namespace, variable.name);
  current.dispatch({
    changes: { from, to: Math.min(range.to, length), insert: text },
    selection: EditorSelection.cursor(from + text.length),
    userEvent: 'input',
    scrollIntoView: true,
  });
  closePicker();
}

defineExpose({ focus: () => view.value?.focus() });
</script>

<template>
  <div class="template-editor" :class="{ 'is-multiline': multiline, 'is-disabled': isDisabled }">
    <div ref="host" class="template-editor__host" />
    <ElPopover
      v-if="!isDisabled"
      v-model:visible="pickerOpen"
      trigger="click"
      placement="bottom-end"
      :width="PICKER_WIDTH"
    >
      <template #reference>
        <ElButton
          class="template-editor__insert"
          size="small"
          text
          :aria-label="t('agentCanvas.template.insert')"
          :title="t('agentCanvas.template.insert')"
          @mousedown.prevent
          @click="rememberSelection"
        >
          {x}
        </ElButton>
      </template>
      <VariablePicker
        ref="picker"
        :graph="graph"
        :node-id="nodeId"
        :trusted-only="trustedOnly"
        template
        @pick="pick"
        @close="closePicker"
      />
    </ElPopover>
  </div>
</template>

<style scoped lang="scss">
.template-editor {
  position: relative;
  width: 100%;
  line-height: 22px;
  background: var(--el-fill-color-blank);
  border: 1px solid var(--el-border-color);
  border-radius: var(--el-border-radius-base);
  transition: border-color var(--el-transition-duration);

  &:hover {
    border-color: var(--el-border-color-hover);
  }

  &:focus-within {
    border-color: var(--el-color-primary);
  }

  &.is-disabled {
    background: var(--el-disabled-bg-color);
    border-color: var(--el-disabled-border-color);
  }

  &__host {
    padding-right: 36px;
  }

  &.is-multiline &__host :deep(.cm-content) {
    min-height: 66px;
  }

  &__host :deep(.cm-editor) {
    max-height: 320px;
    outline: none;
  }

  &__host :deep(.cm-scroller) {
    font-family: inherit;
  }

  &__host :deep(.cm-line) {
    padding: 0 11px;
  }

  &__host :deep(.cm-placeholder) {
    color: var(--el-text-color-placeholder);
  }

  &__host :deep(.template-chip) {
    display: inline-block;
    padding: 0 6px;
    margin: 0 1px;
    font-size: 12px;
    line-height: 20px;
    color: var(--el-color-primary);
    white-space: nowrap;
    background: var(--el-color-primary-light-9);
    border-radius: 4px;
  }

  &__host :deep(.template-chip.is-invalid) {
    color: var(--el-color-danger);
    background: var(--el-color-danger-light-9);
  }

  &__insert {
    position: absolute;
    right: 2px;
    bottom: 2px;
    font-family: monospace;
  }
}

// 字段下有问题时边框跟着变色（IssueFormItem 改的是 --el-color-danger）
.el-form-item.is-error .template-editor {
  border-color: var(--el-color-danger);
}
</style>
