<script setup lang="ts">
import { ElButton, ElDialog, ElRadioButton, ElRadioGroup, vLoading } from 'element-plus';
import { computed, ref, shallowRef, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import {
  type AgentOut,
  type AgentVersionDetailOut,
  type AgentVersionOut,
  getAgentVersion,
} from '@/api/agents';
import { problemMessage } from '@/api/problem';
import EmptyState from '@/components/common/EmptyState.vue';
import StatusTag from '@/components/common/StatusTag.vue';
import { useLatestLoad } from '@/composables/useLatestLoad';
import WorkflowCanvas from '@/workflow/canvas/WorkflowCanvas.vue';
import SimpleForm from '../build/SimpleForm.vue';
import { agentAllows } from '../tabs';
import RestoreDraftAction from './RestoreDraftAction.vue';

/**
 * 历史版本的只读查看（admin-agent-v1.md 第 6 节）：全屏弹窗，按 GET …/versions/{id} 取图。
 * 和编排页签一样按版本的 shape 选：简单形状默认是只读表单，可以切到只读画布；自定义形状只有画布。
 * 只读画布只传 graph 和 readonly（不给 issues：草稿的问题和这个版本无关；没有运行的桥，不显示运行状态）。
 * 右上角：「对比」都有，emit compare 由页签打开和草稿的对比；「覆盖草稿」要 edit，成功后关掉弹窗并 emit restored。
 */
defineOptions({ name: 'VersionViewer' });

const props = defineProps<{
  agent: AgentOut;
  version: AgentVersionOut;
}>();

const visible = defineModel<boolean>({ required: true });

const emit = defineEmits<{ restored: []; compare: [] }>();

type ViewMode = 'form' | 'canvas';

const MODES: readonly ViewMode[] = ['form', 'canvas'];

const { t } = useI18n();
const detail = shallowRef<AgentVersionDetailOut>();
const load = useLatestLoad();
const mode = ref<ViewMode>('form');
const canRestore = computed(() => agentAllows(props.agent, 'edit'));
const simple = computed(() => detail.value?.shape === 'simple');
const formShown = computed(() => simple.value && mode.value === 'form');

function reload(): Promise<void> {
  const versionId = props.version.id;
  return load.run(
    (signal) => getAgentVersion(props.agent.id, versionId, signal),
    (next) => {
      detail.value = next;
    },
  );
}

watch(
  () => [visible.value, props.version.id] as const,
  ([open]) => {
    if (open) {
      detail.value = undefined;
      mode.value = 'form';
      void reload();
    }
  },
  { immediate: true },
);

function onRestored(): void {
  visible.value = false;
  emit('restored');
}
</script>

<template>
  <ElDialog
    v-model="visible"
    class="version-viewer__dialog"
    body-class="version-viewer__body"
    fullscreen
    append-to-body
    destroy-on-close
  >
    <template #header="{ titleId }">
      <div class="version-viewer__header">
        <h2 :id="titleId" class="version-viewer__title">
          {{ t('agentVersions.version', { version: version.version }) }}
        </h2>
        <StatusTag v-if="version.is_current" tone="success" :label="t('agentVersions.current')" />
        <ElRadioGroup v-if="simple" v-model="mode" class="version-viewer__modes" size="small">
          <ElRadioButton v-for="item in MODES" :key="item" :value="item">
            {{ t(`agentVersions.viewer.modes.${item}`) }}
          </ElRadioButton>
        </ElRadioGroup>
        <div class="version-viewer__actions">
          <ElButton @click="emit('compare')">{{ t('agentVersions.actions.compare') }}</ElButton>
          <RestoreDraftAction
            v-if="canRestore"
            :agent-id="agent.id"
            :version="version"
            @restored="onRestored"
          />
        </div>
      </div>
    </template>
    <div v-loading="load.loading" class="version-viewer">
      <EmptyState v-if="load.failed" :text="problemMessage(load.error)">
        <ElButton link type="primary" @click="reload">{{ t('common.retry') }}</ElButton>
      </EmptyState>
      <template v-else-if="detail">
        <div v-if="formShown" class="version-viewer__form">
          <SimpleForm :graph="detail.graph" disabled />
        </div>
        <WorkflowCanvas v-else class="version-viewer__canvas" :graph="detail.graph" readonly />
      </template>
    </div>
  </ElDialog>
</template>

<style scoped lang="scss">
// 全屏弹窗的正文占满标题栏以下的高度：画布按它定高，表单在里面滚动
:global(.version-viewer__dialog) {
  display: flex;
  flex-direction: column;
}

:global(.version-viewer__body) {
  flex: 1;
  min-height: 0;
  overflow: auto;
}

.version-viewer {
  display: flex;
  flex-direction: column;
  height: 100%;
  min-height: 240px;

  &__form {
    width: 100%;
    max-width: 960px;
    margin: 0 auto;
  }

  &__canvas {
    flex: 1;
    min-height: 0;
  }

  &__header {
    display: flex;
    gap: 8px;
    align-items: center;
    min-width: 0;
  }

  &__title {
    margin: 0;
    font-size: 18px;
    font-weight: 600;
    line-height: 1.4;
    color: var(--ap-text-primary);
  }

  &__modes {
    margin-left: 8px;
  }

  // 关闭按钮在标题栏最右（ElDialog 已给它留出位置），对比、覆盖草稿挨着它
  &__actions {
    display: flex;
    gap: 8px;
    align-items: center;
    margin-left: auto;

    // ElButton 相邻时自带左外边距，这里统一用 gap
    :deep(.el-button + .el-button) {
      margin-left: 0;
    }
  }
}
</style>
