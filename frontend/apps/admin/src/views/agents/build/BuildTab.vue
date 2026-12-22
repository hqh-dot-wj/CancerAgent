<script setup lang="ts">
import { ElButton, vLoading } from 'element-plus';
import { computed, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import EmptyState from '@/components/common/EmptyState.vue';
import { createRunBridge, provideRunBridge } from '@/workflow/canvas/runBridge';
import { useNarrowWindow } from '@/workflow/canvas/useNarrowWindow';
import WorkflowCanvas from '@/workflow/canvas/WorkflowCanvas.vue';
import type { Issue } from '@/workflow/dsl/types';
import { useDraftEditorContext } from '@/workflow/editor/context';
import DebugPanel from '../debug/DebugPanel.vue';
import NodeRunTab from '../debug/NodeRunTab.vue';
import { agentAllows, type AgentTabProps, useTabActive } from '../tabs';
import BuildToolbar from './BuildToolbar.vue';
import SimpleForm from './SimpleForm.vue';

/**
 * 编排页签（要 view，admin-agent-v1.md 第 1.3、3 节）：工具栏，下面是表单或画布；有 edit 时右侧是调试面板。
 * - 简单形状默认是表单，能切到画布（切换前先把待保存的修改存掉）；自定义形状只有画布；
 * - 画布和调试面板之间建一个运行的桥（createRunBridge）：画布上点「试跑」「从这里运行」时先展开调试面板；
 * - 调试面板有 edit 时一直挂着，收起只是隐藏，桥上的登记和调试会话都不丢；
 * - 窗口比 1440px 窄时节点配置面板和调试面板只开一个；编排区最小宽 1280px，更窄时整页横向滚动。
 * 占满页签内容区的高度（路由带 meta.fullHeight），表单和调试面板各自滚动。
 * 编辑器要定位问题时（focusRequest）：表单或画布里有这个字段就滚过去并聚焦，没有就打开工具栏的问题列表。
 */
defineOptions({ name: 'AgentBuildTab' });

const props = defineProps<AgentTabProps>();

defineEmits<{ changed: [] }>();

interface Locator {
  focusField(nodeId: string | null, path: string | null): boolean;
}

const { t } = useI18n();
const editor = useDraftEditorContext();
const { graph, meta, loading, readonly, issues, focusRequest, issueListOpen } = editor;
const active = useTabActive('build');
const editable = computed(() => agentAllows(props.agent, 'edit'));
const custom = computed(() => meta.value?.shape === 'custom');
const limitBounds = computed(() => meta.value?.limitBounds ?? null);
const form = ref<InstanceType<typeof SimpleForm>>();
const canvas = ref<InstanceType<typeof WorkflowCanvas>>();
const narrow = useNarrowWindow();

const debugOpen = ref(false);
const canvasChosen = ref(false);
const canvasMode = computed(() => custom.value || canvasChosen.value);
const locator = computed<Locator | undefined>(() => (canvasMode.value ? canvas.value : form.value));

provideRunBridge(
  createRunBridge({
    onAction: () => {
      debugOpen.value = true;
    },
  }),
);

/** 切换前先存：存不上时不切回表单（本地的图可能已经不是简单形状） */
async function setMode(toCanvas: boolean): Promise<void> {
  if (toCanvas) {
    canvasChosen.value = true;
    return;
  }
  if (await editor.flush()) {
    canvasChosen.value = false;
  }
}

// 窄屏：配置面板和调试面板只开一个
watch(debugOpen, (open) => {
  if (open && narrow.value) {
    canvas.value?.closePanel();
  }
});
watch(
  () => canvas.value?.panelOpen ?? false,
  (open) => {
    if (open && narrow.value) {
      debugOpen.value = false;
    }
  },
);

/** 能处理定位了：页签显示着、草稿加载完；有图时还要等表单或画布挂上 */
function canLocate(target: Locator | undefined): boolean {
  return active.value && !loading.value && (graph.value === null || target !== undefined);
}

function locate(issue: Issue, target: Locator | undefined): void {
  const found = target?.focusField(issue.node_id ?? null, issue.path ?? null) ?? false;
  issueListOpen.value = !found;
  editor.clearFocus();
}

// 在别的页签点了定位：详情页先切过来（这个页签可能才第一次挂载），等表单或画布渲染好再定位
watch(
  [focusRequest, locator, active, loading],
  ([issue, target]) => {
    if (issue && canLocate(target)) {
      locate(issue, target);
    }
  },
  { flush: 'post', immediate: true },
);

function reload(): void {
  void editor.reload();
}
</script>

<template>
  <div class="agent-build-tab" :class="{ 'is-canvas': canvasMode }">
    <BuildToolbar
      v-model:debug-open="debugOpen"
      :editable="editable"
      :switchable="graph !== null && !custom"
      :canvas="canvasMode"
      :settings-open="canvas?.settingsOpen ?? false"
      @mode="setMode"
      @arrange="canvas?.arrange()"
      @settings="canvas?.toggleSettings()"
    />
    <div class="agent-build-tab__body">
      <div v-loading="loading" class="agent-build-tab__main">
        <template v-if="graph">
          <WorkflowCanvas
            v-if="canvasMode"
            ref="canvas"
            :graph="graph"
            :readonly="readonly"
            :issues="issues"
            :limit-bounds="limitBounds"
            @apply="editor.apply"
          >
            <template #run="{ nodeId }">
              <NodeRunTab :node-id="nodeId" />
            </template>
          </WorkflowCanvas>
          <SimpleForm
            v-else
            ref="form"
            :graph="graph"
            :disabled="readonly"
            :issues="issues"
            :limit-bounds="limitBounds"
            @apply="editor.apply"
          />
        </template>
        <EmptyState v-else-if="!loading" :text="t('common.loadFailed')">
          <ElButton @click="reload">{{ t('common.retry') }}</ElButton>
        </EmptyState>
      </div>
      <aside v-if="editable" v-show="debugOpen" class="agent-build-tab__debug">
        <DebugPanel :agent="agent" />
      </aside>
    </div>
  </div>
</template>

<style scoped lang="scss">
.agent-build-tab {
  display: flex;
  flex-direction: column;
  min-width: 1280px;
  height: 100%;
  min-height: 0;

  &__body {
    display: flex;
    flex: 1;
    gap: 16px;
    min-height: 0;
  }

  &__main {
    flex: 1;
    min-width: 0;
    overflow: auto;
  }

  // 画布自己平移缩放，外面不滚动
  &.is-canvas &__main {
    overflow: hidden;
  }

  &__debug {
    flex: none;
    width: 400px;
    min-height: 0;
    padding-left: 16px;
    overflow: auto;
    border-left: 1px solid var(--el-border-color-lighter);
  }
}
</style>
