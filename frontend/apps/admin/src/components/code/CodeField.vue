<script setup lang="ts">
import { FullScreen } from '@element-plus/icons-vue';
import { ElButton, ElDialog } from 'element-plus';
import { ref } from 'vue';
import { useI18n } from 'vue-i18n';
import CodeEditor from './CodeEditor.vue';
import type { CodeMark } from './issueMarks';
import type { CodeLanguage } from './languages';

/**
 * 代码字段（executor-v1.md 11.1、11.3）：表单里的编辑器，右上角的按钮放大编辑，打开全屏弹窗里的另一个编辑器。
 * 两个编辑器改的是同一个值，哪边改都照常 emit，另一边跟着同步；关掉弹窗不用另存。问题标记两边都有。
 * 只读时编辑器跟着 ElForm 的 disabled，放大按钮照样能点，用来看长代码。
 */
defineOptions({ name: 'CodeField' });

withDefaults(
  defineProps<{
    modelValue: string;
    label: string;
    maxLength: number;
    language?: CodeLanguage;
    marks?: readonly CodeMark[];
  }>(),
  { language: 'python', marks: () => [] },
);

const emit = defineEmits<{ 'update:modelValue': [value: string] }>();

const { t } = useI18n();
const enlarged = ref(false);
const large = ref<InstanceType<typeof CodeEditor>>();

function update(value: string): void {
  emit('update:modelValue', value);
}
</script>

<template>
  <div class="code-field">
    <CodeEditor
      :model-value="modelValue"
      :language="language"
      :max-length="maxLength"
      :marks="marks"
      :aria-label="label"
      @update:model-value="update"
    />
    <!-- 显式的 false 盖过 ElForm 的 disabled：只读时也能放大查看 -->
    <ElButton
      class="code-field__expand"
      :icon="FullScreen"
      size="small"
      text
      :disabled="false"
      :aria-label="t('common.expand')"
      :title="t('common.expand')"
      @click="enlarged = true"
    />
    <ElDialog
      v-model="enlarged"
      class="code-field__dialog"
      body-class="code-field__dialog-body"
      :title="label"
      fullscreen
      append-to-body
      destroy-on-close
      @opened="large?.focus()"
    >
      <CodeEditor
        ref="large"
        :model-value="modelValue"
        :language="language"
        :max-length="maxLength"
        :marks="marks"
        :aria-label="label"
        large
        @update:model-value="update"
      />
    </ElDialog>
  </div>
</template>

<style scoped lang="scss">
.code-field {
  position: relative;
  width: 100%;

  // 给右上角的放大按钮让出位置，长行不会被它盖住
  :deep(.cm-content) {
    padding-right: 32px;
  }

  &__expand {
    position: absolute;
    top: 4px;
    right: 4px;
    z-index: 1;
  }
}

// 全屏弹窗的正文占满标题栏以下的高度，编辑器按它定高
:global(.code-field__dialog) {
  display: flex;
  flex-direction: column;
}

:global(.code-field__dialog-body) {
  flex: 1;
  min-height: 0;
}
</style>
