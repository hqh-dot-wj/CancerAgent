<script setup lang="ts">
import { ElTabPane, ElTabs } from 'element-plus';
import { computed, inject, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import ErrorPolicyFields from '../controls/ErrorPolicyFields.vue';
import { focusFieldIn } from '../controls/fieldFocus';
import type { GraphOp } from '../dsl/graph';
import type { AnyNode, Graph, Issue } from '../dsl/types';
import { DRAFT_EDITOR_KEY } from '../editor/context';
import { provideIssueSource } from '../editor/issues';
import { type InspectorTab, useCanvasRegistry } from './context';
import InspectorHeader from './InspectorHeader.vue';
import { type NodeMenuAction, runActions } from './menuActions';
import { useRunBridge } from './runBridge';
import UnmatchedIssues from './UnmatchedIssues.vue';

/**
 * 节点的配置面板（admin-agent-v1.md 第 4.4 节），在画布右侧，选中一个节点时出现：
 * - 面板头见 InspectorHeader；
 * - 「配置」：注册表里这种节点的 panel，props { graph, node, disabled }，按 node.id 作 key；
 *   面板 emit 的 apply 原样交给画布。面板的根已经是 ElForm（带 disabled），这里不再包；
 *   支持错误策略的节点（spec.supportsErrorPolicy）在面板后面多一组「出错时」（ErrorPolicyFields，M2.4）；
 * - 「运行」：只在画布当前显示的运行里有这个节点、画布给了 run 插槽时出现，内容是插槽；
 * - 字段的问题：这个节点的问题经 provideIssueSource 交给面板的字段，没有字段认领的列在顶部。
 * 外框能获得焦点（tabindex），焦点在面板上时画布的撤销重做快捷键照样生效。
 */
defineOptions({ name: 'NodeInspector' });

const props = defineProps<{
  graph: Graph;
  node: AnyNode;
  readonly: boolean;
  issues: readonly Issue[];
}>();

const tab = defineModel<InspectorTab>('tab', { default: 'config' });

const emit = defineEmits<{ apply: [op: GraphOp]; action: [action: NodeMenuAction]; close: [] }>();

const slots = defineSlots<{ run?(props: { nodeId: string }): unknown }>();

const { t } = useI18n();
const registry = useCanvasRegistry();
const bridge = useRunBridge();
const editor = inject(DRAFT_EDITOR_KEY, null);
const body = ref<HTMLElement>();

const spec = computed(() => registry.lookup(props.node.type));
const nodeIssues = computed(() => props.issues.filter((issue) => issue.node_id === props.node.id));
provideIssueSource({ issues: nodeIssues, staleFields: editor?.staleFields });

const hasRun = computed(
  () => slots.run !== undefined && (bridge?.view.value?.nodes.has(props.node.id) ?? false),
);
const activeTab = computed<InspectorTab>({
  get: () => (hasRun.value ? tab.value : 'config'),
  set: (next) => {
    tab.value = next;
  },
});
const actions = computed(() =>
  runActions({
    type: props.node.type,
    spec: spec.value,
    editable: !props.readonly,
    run: bridge ? { canTest: bridge.canTest.value, canRunFrom: bridge.canRunFrom.value } : null,
  }),
);

function apply(op: GraphOp): void {
  if (!props.readonly) {
    emit('apply', op);
  }
}

function rename(title: string): void {
  apply({ type: 'node.title', nodeId: props.node.id, title });
}

/** 定位问题：切回「配置」，展开字段外层的折叠面板，滚过去并聚焦；面板里没有这个字段时返回 false */
function focusField(nodeId: string | null, path: string | null): boolean {
  tab.value = 'config';
  return focusFieldIn(body.value, nodeId, path);
}

defineExpose({ focusField });
</script>

<template>
  <section class="node-inspector" tabindex="-1" :data-node="node.id">
    <InspectorHeader
      :node="node"
      :spec="spec"
      :readonly="readonly"
      :actions="actions"
      @rename="rename"
      @action="emit('action', $event)"
      @close="emit('close')"
    />
    <ElTabs v-model="activeTab" class="node-inspector__tabs" :class="{ 'is-single': !hasRun }">
      <ElTabPane :label="t('agentCanvas.inspector.config')" name="config">
        <div ref="body" class="node-inspector__body">
          <UnmatchedIssues />
          <component
            :is="spec.panel"
            v-if="spec"
            :key="node.id"
            :graph="graph"
            :node="node"
            :disabled="readonly"
            @apply="apply"
          />
          <p v-else class="node-inspector__unsupported">{{ t('agentCanvas.node.unsupported') }}</p>
          <ErrorPolicyFields
            v-if="spec?.supportsErrorPolicy"
            :key="`${node.id}:error-policy`"
            :graph="graph"
            :node="node"
            :disabled="readonly"
            @apply="apply"
          />
        </div>
      </ElTabPane>
      <ElTabPane v-if="hasRun" :label="t('agentCanvas.inspector.run')" name="run" lazy>
        <div class="node-inspector__body">
          <slot name="run" :node-id="node.id" />
        </div>
      </ElTabPane>
    </ElTabs>
  </section>
</template>

<style scoped lang="scss">
.node-inspector {
  display: flex;
  flex-direction: column;
  height: 100%;
  min-height: 0;
  outline: none;

  &__tabs {
    display: flex;
    flex: 1;
    flex-direction: column;
    min-height: 0;

    :deep(.el-tabs__header) {
      flex: none;
      padding: 0 16px;
      margin: 0;
    }

    :deep(.el-tabs__content) {
      flex: 1;
      min-height: 0;
      overflow: auto;
    }

    &.is-single :deep(.el-tabs__header) {
      display: none;
    }
  }

  &__body {
    padding: 16px;
  }

  &__unsupported {
    margin: 0;
    font-size: 14px;
    color: var(--ap-text-secondary);
  }
}
</style>
