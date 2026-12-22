<script setup lang="ts">
import { Handle, Position, useVueFlow } from '@xyflow/vue';
import { ElIcon } from 'element-plus';
import { computed, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { outletLabelKey, useNodeNames } from '../controls/labels';
import { HANDLE_ERROR } from '../dsl/nodeIo';
import { keyOfIssue, staleKey } from '../editor/issues';
import { useCanvasContext } from './context';
import { type CanvasNodeData, HANDLE_IN } from './mapping';
import NodeIssueDot from './NodeIssueDot.vue';
import NodeRunBadge from './NodeRunBadge.vue';
import { type NodeOutlets, nodeOutlets } from './outlets';
import OutletHandle from './OutletHandle.vue';
import OutletRow from './OutletRow.vue';
import { useRunBridge } from './runBridge';

/**
 * 节点的外框（admin-agent-v1.md 第 4.4 节），所有类型共用，画布经 Vue Flow 的 #node-<type> 插槽画它：
 * - 头部：类型图标、title（没有时用类型名）、运行状态（有运行的桥时）、问题标记；
 * - 正文：注册表里这种节点的 card，props { node, kind }；没登记的类型只写「暂不支持的节点」；
 * - 入口在左（开始节点没有）；出口恰好只有一个 out 时外框画在右边，多出口由卡片逐个放 OutletRow；
 *   选了「走失败分支」时末尾多一行 error 出口。出口变了（条件、类别增删）时调 updateNodeInternals。
 * 节点的 props 只取用到的几项（id、data、selected），配置按 id 从画布的上下文取。
 */
defineOptions({ name: 'NodeFrame' });

const props = defineProps<{ id: string; data: CanvasNodeData; selected?: boolean }>();

const NO_OUTLETS: NodeOutlets = { frame: null, error: false, orphans: [], all: [] };
const START_TYPE = 'start';

const { t } = useI18n();
const { nodeName } = useNodeNames();
const context = useCanvasContext();
const bridge = useRunBridge();
const { updateNodeInternals } = useVueFlow();

const node = computed(() => context?.nodes.value.get(props.id) ?? null);
const spec = computed(() => (node.value ? context?.registry.lookup(node.value.type) : undefined));
const kind = computed(() => context?.kind.value ?? 'chat');
const readonly = computed(() => context?.readonly.value ?? true);
const outlets = computed(() =>
  node.value && context
    ? nodeOutlets(context.registry, context.graph.value, node.value)
    : NO_OUTLETS,
);
const hasInlet = computed(() => node.value !== null && node.value.type !== START_TYPE);
const name = computed(() => (node.value ? nodeName(node.value) : props.id));
const run = computed(() => bridge?.view.value?.nodes.get(props.id) ?? null);
const issues = computed(() => context?.issues.value.get(props.id) ?? []);
const stale = computed(() => {
  const changed = context?.staleFields?.value;
  return issues.value.every((issue) => staleKey(changed, keyOfIssue(issue)));
});

// 出口的个数、id 变了：Vue Flow 要重新量连接点的位置，线才接得上
watch(
  () => outlets.value.all.join('\n'),
  () => updateNodeInternals([props.id]),
  { flush: 'post' },
);
</script>

<template>
  <div
    class="node-frame"
    :class="{
      'is-selected': selected,
      'is-skipped': run?.status === 'skipped',
      'is-unsupported': !spec,
    }"
    :data-node="id"
  >
    <Handle
      v-if="hasInlet"
      :id="HANDLE_IN"
      type="target"
      class="node-frame__inlet"
      :position="Position.Left"
      :is-connectable="!readonly && spec !== undefined"
    />
    <div class="node-frame__header">
      <ElIcon v-if="spec" class="node-frame__icon"><component :is="spec.icon" /></ElIcon>
      <span class="node-frame__title" :title="name">{{ name }}</span>
      <NodeRunBadge v-if="run" :run="run" />
      <NodeIssueDot v-if="issues.length > 0" :issues="issues" :stale="stale" />
    </div>
    <div class="node-frame__body">
      <component :is="spec.card" v-if="spec && node" :node="node" :kind="kind" />
      <span v-else class="node-frame__unsupported">{{ t('agentCanvas.node.unsupported') }}</span>
      <OutletRow v-if="outlets.error" :outlet-id="HANDLE_ERROR">
        {{ t(outletLabelKey(HANDLE_ERROR)) }}
      </OutletRow>
    </div>
    <div v-if="outlets.frame" class="node-frame__outlet">
      <OutletHandle :outlet-id="outlets.frame" />
    </div>
    <div v-if="outlets.orphans.length > 0" class="node-frame__orphans">
      <div v-for="outlet in outlets.orphans" :key="outlet" class="node-frame__orphan">
        <OutletHandle :outlet-id="outlet" :connectable="false" />
      </div>
    </div>
  </div>
</template>

<style scoped lang="scss">
.node-frame {
  --node-frame-padding: 12px;

  position: relative;
  width: 240px;
  font-size: 12px;
  line-height: 20px;
  color: var(--ap-text-secondary);
  background: var(--ap-bg-surface);
  border: 1px solid var(--ap-border-color);
  border-radius: 8px;
  box-shadow: 0 1px 2px rgb(15 23 42 / 6%);

  &.is-selected {
    border-color: var(--el-color-primary);
    box-shadow: 0 0 0 1px var(--el-color-primary);
  }

  &.is-skipped {
    opacity: 0.5;
  }

  &__inlet {
    width: 10px;
    height: 10px;
    background: var(--ap-bg-surface);
    border: 2px solid var(--el-color-primary);
  }

  &__header {
    display: flex;
    gap: 6px;
    align-items: center;
    padding: 8px var(--node-frame-padding);
    font-size: 13px;
    font-weight: 500;
    color: var(--ap-text-primary);
  }

  &__icon {
    flex: none;
    font-size: 16px;
    color: var(--el-color-primary);
  }

  &__title {
    flex: 1;
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  &__body {
    padding: 0 var(--node-frame-padding) 8px;

    &:empty {
      display: none;
    }
  }

  &.is-unsupported &__icon,
  &__unsupported {
    color: var(--el-text-color-placeholder);
  }

  // 只有一个 out：连接点落在右边框的正中
  &__outlet {
    position: absolute;
    top: 0;
    right: 0;
    bottom: 0;
    width: 0;
  }

  // 没登记的类型：已有的线用到的出口竖着排在右边框上
  &__orphans {
    position: absolute;
    top: 0;
    right: 0;
    bottom: 0;
    display: flex;
    flex-direction: column;
    justify-content: space-evenly;
  }

  &__orphan {
    position: relative;
    height: 12px;
  }
}
</style>
