<script setup lang="ts">
import { ElButton, vLoading } from 'element-plus';
import { computed, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import EmptyState from '@/components/common/EmptyState.vue';
import type { Issue } from '@/workflow/dsl/types';
import { useDraftEditorContext } from '@/workflow/editor/context';
import DebugPanel from '../debug/DebugPanel.vue';
import { agentAllows, type AgentTabProps, useTabActive } from '../tabs';
import BuildToolbar from './BuildToolbar.vue';
import SimpleForm from './SimpleForm.vue';

/**
 * 编排页签（要 view，admin-agent-v1.md 第 1.3、3 节）：工具栏，下面是表单；有 edit 时右侧是调试面板
 * （宽 400px，第一次打开时才挂载，之后收起只隐藏，会话不丢）。M2.1 只有表单：自定义形状
 * （只能经接口造出来）表单编辑不了，只写一句空态，M2.2 换成画布。
 * 占满页签内容区的高度（路由带 meta.fullHeight），表单和调试面板各自滚动。
 * 编辑器要定位问题时（focusRequest）：表单里有这个字段就滚过去并聚焦，没有就打开工具栏的问题列表。
 */
defineOptions({ name: 'AgentBuildTab' });

const props = defineProps<AgentTabProps>();

defineEmits<{ changed: [] }>();

type FormInstance = InstanceType<typeof SimpleForm>;

const { t } = useI18n();
const editor = useDraftEditorContext();
const { graph, meta, loading, readonly, issues, focusRequest, issueListOpen } = editor;
const active = useTabActive('build');
const editable = computed(() => agentAllows(props.agent, 'edit'));
const custom = computed(() => meta.value?.shape === 'custom');
const formShown = computed(() => graph.value !== null && !custom.value);
const limitBounds = computed(() => meta.value?.limitBounds ?? null);
const form = ref<FormInstance>();

const debugOpen = ref(false);
const debugMounted = ref(false);
watch(debugOpen, (open) => {
  if (open) {
    debugMounted.value = true;
  }
});

/** 能处理定位了：页签显示着、草稿加载完；要显示表单时还要等它挂上 */
function canLocate(formInstance: FormInstance | undefined): boolean {
  return active.value && !loading.value && (!formShown.value || formInstance !== undefined);
}

function locate(issue: Issue, formInstance: FormInstance | undefined): void {
  const found = formInstance?.focusField(issue.node_id ?? null, issue.path ?? null) ?? false;
  issueListOpen.value = !found;
  editor.clearFocus();
}

// 在别的页签点了定位：详情页先切过来（这个页签可能才第一次挂载），等表单渲染好再定位
watch(
  [focusRequest, form, active, loading],
  ([issue, formInstance]) => {
    if (issue && canLocate(formInstance)) {
      locate(issue, formInstance);
    }
  },
  { flush: 'post', immediate: true },
);

function reload(): void {
  void editor.reload();
}
</script>

<template>
  <div class="agent-build-tab">
    <BuildToolbar v-model:debug-open="debugOpen" :editable="editable" />
    <div class="agent-build-tab__body">
      <div v-loading="loading" class="agent-build-tab__main">
        <EmptyState v-if="custom" :text="t('agentCanvas.customShape')" />
        <SimpleForm
          v-else-if="graph"
          ref="form"
          :graph="graph"
          :disabled="readonly"
          :issues="issues"
          :limit-bounds="limitBounds"
          @apply="editor.apply"
        />
        <EmptyState v-else-if="!loading" :text="t('common.loadFailed')">
          <ElButton @click="reload">{{ t('common.retry') }}</ElButton>
        </EmptyState>
      </div>
      <aside v-if="editable && debugMounted" v-show="debugOpen" class="agent-build-tab__debug">
        <DebugPanel :agent="agent" />
      </aside>
    </div>
  </div>
</template>

<style scoped lang="scss">
.agent-build-tab {
  display: flex;
  flex-direction: column;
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
