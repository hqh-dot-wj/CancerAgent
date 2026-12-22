<script setup lang="ts">
import { ElButton, ElPopover } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import { type SaveStatus, useDraftEditorContext } from '@/workflow/editor/context';
import IssueList from '@/workflow/editor/IssueList.vue';

/**
 * 编排页签的工具栏（admin-agent-v1.md 第 3.1 节在 M2.1 出现的几项）：保存状态（有 edit）、
 * 「问题 n」（有问题时，点开是问题列表，开关就是 editor.issueListOpen）、调试（有 edit）。
 * 表单 / 画布切换、撤销重做、整理、流程设置是 M2.2 的。
 */
defineOptions({ name: 'BuildToolbar' });

defineProps<{
  /** 有 edit：显示保存状态和「调试」 */
  editable: boolean;
}>();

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

const { t } = useI18n();
const editor = useDraftEditorContext();
const { graph, issues, issueListOpen, saveStatus } = editor;

const issueType = computed(() =>
  issues.value.some((issue) => issue.level === 'error') ? 'danger' : 'warning',
);

function setIssueListOpen(open: boolean): void {
  issueListOpen.value = open;
}

function retry(): void {
  void editor.flush();
}
</script>

<template>
  <div class="build-toolbar">
    <template v-if="editable">
      <span class="build-toolbar__save" :class="`is-${saveStatus}`" role="status">
        {{ t(SAVE_TEXT[saveStatus]) }}
      </span>
      <ElButton v-if="saveStatus === 'failed'" link type="primary" @click="retry">
        {{ t('common.retry') }}
      </ElButton>
    </template>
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

  &__debug {
    margin-left: auto;
  }
}
</style>
