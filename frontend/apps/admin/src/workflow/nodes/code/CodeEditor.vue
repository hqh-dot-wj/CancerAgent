<script setup lang="ts">
import { defaultKeymap, history, historyKeymap, indentWithTab } from '@codemirror/commands';
import { python } from '@codemirror/lang-python';
import {
  bracketMatching,
  defaultHighlightStyle,
  indentOnInput,
  indentUnit,
  syntaxHighlighting,
} from '@codemirror/language';
import { Compartment, EditorState, type Extension, Transaction } from '@codemirror/state';
import {
  EditorView,
  highlightActiveLineGutter,
  keymap,
  lineNumbers,
  type ViewUpdate,
} from '@codemirror/view';
import { useFormDisabled } from 'element-plus';
import { onBeforeUnmount, onMounted, ref, shallowRef, watch } from 'vue';
import {
  editableState,
  externalChange,
  maxLengthFilter,
  minimalChange,
} from '../../controls/templateExtensions';
import { CODE_MAX_LENGTH } from './code';

/**
 * Python 代码编辑器（executor-v1.md 11.1，CodeMirror 6）：行号、语法高亮、括号匹配、Tab 缩进 4 个空格。
 * 值就是代码原文，不检查语法；超过 65536 个字符的输入整笔不接受（同模板编辑器的事务过滤）。
 * 外部改了值（另一个编辑器、撤销、服务端返回）时只换不同的那一段，不回传、不进编辑器自己的撤销历史。
 * 只读跟着所在 ElForm 的 disabled。large 时撑满父元素的高度（放大编辑的弹窗里）。
 */
defineOptions({ name: 'CodeEditor' });

const props = withDefaults(
  defineProps<{
    modelValue: string;
    ariaLabel?: string;
    /** 不给时跟着所在 ElForm 的 disabled，同 Element Plus 的控件 */
    disabled?: boolean;
    large?: boolean;
  }>(),
  { ariaLabel: undefined, disabled: undefined, large: false },
);

const emit = defineEmits<{ 'update:modelValue': [value: string] }>();

const INDENT = '    ';

const host = ref<HTMLElement>();
const view = shallowRef<EditorView>();
const editable = new Compartment();
const isDisabled = useFormDisabled();

function onUpdate(update: ViewUpdate): void {
  const local = update.transactions.some((tr) => tr.docChanged && !tr.annotation(externalChange));
  if (local) {
    emit('update:modelValue', update.state.doc.toString());
  }
}

function extensions(): Extension[] {
  return [
    lineNumbers(),
    highlightActiveLineGutter(),
    history(),
    indentOnInput(),
    bracketMatching(),
    syntaxHighlighting(defaultHighlightStyle, { fallback: true }),
    python(),
    indentUnit.of(INDENT),
    EditorState.tabSize.of(INDENT.length),
    keymap.of([...defaultKeymap, ...historyKeymap, indentWithTab]),
    maxLengthFilter(CODE_MAX_LENGTH),
    editable.of(editableState(isDisabled.value)),
    EditorView.contentAttributes.of({
      'aria-label': props.ariaLabel ?? '',
      'aria-multiline': 'true',
    }),
    EditorView.updateListener.of(onUpdate),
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

watch(isDisabled, (disabled) => {
  view.value?.dispatch({ effects: editable.reconfigure(editableState(disabled)) });
});

defineExpose({ focus: () => view.value?.focus() });
</script>

<template>
  <div ref="host" class="code-editor" :class="{ 'is-disabled': isDisabled, 'is-large': large }" />
</template>

<style scoped lang="scss">
.code-editor {
  width: 100%;
  overflow: hidden;
  font-size: 12px;
  line-height: 20px;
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

  &.is-large {
    height: 100%;
  }

  :deep(.cm-editor) {
    min-height: 160px;
    max-height: 360px;
    outline: none;
  }

  &.is-large :deep(.cm-editor) {
    height: 100%;
    max-height: none;
  }

  :deep(.cm-scroller) {
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  }

  :deep(.cm-gutters) {
    color: var(--el-text-color-placeholder);
    background: var(--el-fill-color-light);
    border-right: 1px solid var(--el-border-color-lighter);
  }
}

// 字段下有问题时边框跟着变色（IssueFormItem 改的是 --el-color-danger）
.el-form-item.is-error .code-editor {
  border-color: var(--el-color-danger);
}
</style>
