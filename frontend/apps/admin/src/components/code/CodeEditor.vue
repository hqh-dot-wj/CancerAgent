<script setup lang="ts">
import { defaultKeymap, history, historyKeymap, indentWithTab } from '@codemirror/commands';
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
} from '@/workflow/controls/templateExtensions';
import { type CodeMark, marksEffect, marksExtension } from './issueMarks';
import { type CodeLanguage, LANGUAGES } from './languages';

/**
 * 代码编辑器（CodeMirror 6；executor-v1.md 11.1、11.3）：行号、语法高亮、括号匹配、Tab 缩进
 * （Python 4 个空格，JSON 2 个），按 Esc 再按 Tab 离开编辑器。代码节点、函数工具的代码和 schema 共用。
 * - 值就是原文，不检查语法；超过 maxLength 个字符的输入整笔不接受；
 * - 外部改了值（另一个编辑器、服务端返回）时只换不同的那一段，不回传、不进编辑器自己的撤销历史；
 * - JSON 模式下 marks 按 JSON Pointer 标出问题（波浪下划线，悬停看说明），外部改值后重新定位；
 * - 只读跟着所在 ElForm 的 disabled；large 时撑满父元素的高度（放大编辑的弹窗里）。
 */
defineOptions({ name: 'CodeEditor' });

const props = withDefaults(
  defineProps<{
    modelValue: string;
    maxLength: number;
    language?: CodeLanguage;
    ariaLabel?: string;
    /** 不给时跟着所在 ElForm 的 disabled，同 Element Plus 的控件 */
    disabled?: boolean;
    large?: boolean;
    marks?: readonly CodeMark[];
  }>(),
  { language: 'python', ariaLabel: undefined, disabled: undefined, large: false, marks: () => [] },
);

const emit = defineEmits<{ 'update:modelValue': [value: string] }>();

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
  const setup = LANGUAGES[props.language];
  return [
    lineNumbers(),
    highlightActiveLineGutter(),
    history(),
    indentOnInput(),
    bracketMatching(),
    syntaxHighlighting(defaultHighlightStyle, { fallback: true }),
    setup.extension(),
    indentUnit.of(setup.indent),
    EditorState.tabSize.of(setup.indent.length),
    keymap.of([...defaultKeymap, ...historyKeymap, indentWithTab]),
    maxLengthFilter(props.maxLength),
    marksExtension(),
    editable.of(editableState(isDisabled.value)),
    EditorView.contentAttributes.of({
      'aria-label': props.ariaLabel ?? '',
      'aria-multiline': 'true',
    }),
    EditorView.updateListener.of(onUpdate),
  ];
}

function syncMarks(): void {
  const current = view.value;
  if (current && props.language === 'json') {
    current.dispatch({ effects: marksEffect(current.state, props.marks) });
  }
}

onMounted(() => {
  view.value = new EditorView({
    parent: host.value,
    doc: props.modelValue,
    extensions: extensions(),
  });
  if (props.marks.length > 0) {
    syncMarks();
  }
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
      syncMarks();
    }
  },
);

watch(() => props.marks, syncMarks);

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

  :deep(.cm-issue) {
    text-decoration: underline wavy var(--el-color-danger);
    text-underline-offset: 3px;
    background: var(--el-color-danger-light-9);
  }
}

// 字段下有问题时边框跟着变色（IssueFormItem 改的是 --el-color-danger）
.el-form-item.is-error .code-editor {
  border-color: var(--el-color-danger);
}
</style>
