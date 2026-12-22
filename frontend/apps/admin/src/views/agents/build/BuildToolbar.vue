<script setup lang="ts">
import { RefreshLeft, RefreshRight } from '@element-plus/icons-vue';
import { ElButton, ElPopover, ElRadioButton, ElRadioGroup, ElTooltip } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import { shortcutLabel } from '@/workflow/canvas/shortcuts';
import { type SaveStatus, useDraftEditorContext } from '@/workflow/editor/context';
import IssueList from '@/workflow/editor/IssueList.vue';

/**
 * 编排页签的工具栏（admin-agent-v1.md 第 3.1 节），从左到右：
 * 「表单 / 画布」切换（简单形状）、保存状态（有 edit）、撤销重做（画布且有 edit，悬停显示快捷键）、
 * 「问题 n」（有问题时，点开是问题列表，开关就是 editor.issueListOpen）、整理（画布且有 edit）、
 * 流程设置（画布）、调试（有 edit，靠右）。
 */
defineOptions({ name: 'BuildToolbar' });

withDefaults(
  defineProps<{
    /** 有 edit：显示保存状态、撤销重做、整理和「调试」 */
    editable: boolean;
    /** 简单形状：能在表单和画布之间切换 */
    switchable?: boolean;
    /** 画布模式 */
    canvas?: boolean;
    /** 流程设置开着 */
    settingsOpen?: boolean;
  }>(),
  { switchable: false, canvas: false, settingsOpen: false },
);

const emit = defineEmits<{ mode: [canvas: boolean]; arrange: []; settings: [] }>();

/** 调试面板是否打开 */
const debugOpen = defineModel<boolean>('debugOpen', { default: false });

const ISSUE_LIST_WIDTH = 420;
/** 加载后还没改过（idle）也是和服务端一致，同样写「已保存」 */
const SAVE_TEXT: Readonly<Record<SaveStatus, string>> = {
  idle: 'agentCanvas.save.saved',
  saving: 'agentCanvas.save.saving',
  saved: 'agentCanvas.save.saved',
  failed: 'agentCanvas.save.failed',
};
const CANVAS_MODE = 'canvas';
const FORM_MODE = 'form';

const { t } = useI18n();
const editor = useDraftEditorContext();
const { graph, issues, issueListOpen, saveStatus, canUndo, canRedo } = editor;

const issueType = computed(() =>
  issues.value.some((issue) => issue.level === 'error') ? 'danger' : 'warning',
);

function shortcutText(action: 'undo' | 'redo'): string {
  return t('agentCanvas.toolbar.shortcut', {
    action: t(`agentCanvas.toolbar.${action}`),
    keys: shortcutLabel(action),
  });
}

function setIssueListOpen(open: boolean): void {
  issueListOpen.value = open;
}

function setMode(mode: string | number | boolean | undefined): void {
  emit('mode', mode === CANVAS_MODE);
}

function retry(): void {
  void editor.flush();
}
</script>

<template>
  <div class="build-toolbar">
    <ElRadioGroup
      v-if="switchable"
      class="build-toolbar__mode"
      :model-value="canvas ? CANVAS_MODE : FORM_MODE"
      size="small"
      @update:model-value="setMode"
    >
      <ElRadioButton :value="FORM_MODE">{{ t('agentCanvas.toolbar.form') }}</ElRadioButton>
      <ElRadioButton :value="CANVAS_MODE">{{ t('agentCanvas.toolbar.canvas') }}</ElRadioButton>
    </ElRadioGroup>
    <template v-if="editable">
      <span class="build-toolbar__save" :class="`is-${saveStatus}`" role="status">
        {{ t(SAVE_TEXT[saveStatus]) }}
      </span>
      <ElButton v-if="saveStatus === 'failed'" link type="primary" @click="retry">
        {{ t('common.retry') }}
      </ElButton>
    </template>
    <span v-if="canvas && editable" class="build-toolbar__history">
      <ElTooltip :content="shortcutText('undo')" placement="bottom">
        <span>
          <ElButton
            class="build-toolbar__undo"
            :icon="RefreshLeft"
            text
            :disabled="!canUndo"
            :aria-label="t('agentCanvas.toolbar.undo')"
            @click="editor.undo()"
          />
        </span>
      </ElTooltip>
      <ElTooltip :content="shortcutText('redo')" placement="bottom">
        <span>
          <ElButton
            class="build-toolbar__redo"
            :icon="RefreshRight"
            text
            :disabled="!canRedo"
            :aria-label="t('agentCanvas.toolbar.redo')"
            @click="editor.redo()"
          />
        </span>
      </ElTooltip>
    </span>
    <ElPopover
      v-if="issues.length > 0"
      :visible="issueListOpen"
      trigger="click"
      placement="bottom-start"
      :width="ISSUE_LIST_WIDTH"
      @update:visible="setIssueListOpen"
    >
      <template #reference>
        <ElButton class="build-toolbar__issues" :type="issueType" plain size="small">
          {{ t('agentCanvas.toolbar.issues', { n: issues.length }) }}
        </ElButton>
      </template>
      <IssueList :issues="issues" :graph="graph" @locate="editor.requestFocus" />
    </ElPopover>
    <span v-if="canvas" class="build-toolbar__canvas">
      <ElButton v-if="editable" class="build-toolbar__arrange" @click="emit('arrange')">
        {{ t('agentCanvas.toolbar.arrange') }}
      </ElButton>
      <ElButton
        class="build-toolbar__settings"
        :type="settingsOpen ? 'primary' : 'default'"
        :aria-pressed="settingsOpen"
        @click="emit('settings')"
      >
        {{ t('agentCanvas.toolbar.settings') }}
      </ElButton>
    </span>
    <ElButton
      v-if="editable"
      class="build-toolbar__debug"
      :type="debugOpen ? 'primary' : 'default'"
      :aria-pressed="debugOpen"
      @click="debugOpen = !debugOpen"
    >
      {{ t('agentCanvas.toolbar.debug') }}
    </ElButton>
  </div>
</template>

<style scoped lang="scss">
.build-toolbar {
  display: flex;
  flex: none;
  gap: 12px;
  align-items: center;
  min-height: 32px;
  padding-bottom: 12px;

  &__save {
    font-size: 13px;
    color: var(--ap-text-secondary);

    &.is-failed {
      color: var(--el-color-danger);
    }
  }

  &__history {
    display: inline-flex;
    gap: 4px;
  }

  &__canvas {
    display: inline-flex;
    gap: 12px;

    // Element Plus 给相邻按钮的左外边距，交给 gap
    .el-button + .el-button {
      margin-left: 0;
    }
  }

  &__debug {
    margin-left: auto;
  }
}
</style>
