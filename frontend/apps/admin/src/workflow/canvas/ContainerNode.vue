<script setup lang="ts">
import { Handle, NodeResizeControl, Position } from '@xyflow/vue';
import { ElIcon } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import { outletLabelKey, useNodeNames } from '../controls/labels';
import { HANDLE_BODY, HANDLE_OUT } from '../dsl/nodeIo';
import { keyOfIssue, staleKey } from '../editor/issues';
import { useCanvasContext } from './context';
import { CONTAINER_MIN_SIZE } from './layout';
import { type CanvasNodeData, HANDLE_IN } from './mapping';
import NodeIssueDot from './NodeIssueDot.vue';
import NodeRunBadge from './NodeRunBadge.vue';
import OutletHandle from './OutletHandle.vue';
import { useRunBridge } from './runBridge';

/**
 * 容器（迭代、循环，admin-agent-v1.md 第 4.9 节）在画布上是一块区域，内部的节点是 Vue Flow 的子节点
 * （parentId 指向它，限制在它里面），画在这块区域上：
 * - 标题栏：类型图标、title（没有时用类型名）、卡片（迭代的列表、循环的变量和轮数）、运行状态、问题标记；
 * - 入口在左边框上；out 出口在右边框上；body 出口在区域里的左上，连向容器里的第一个节点，
 *   它的「+」只列能放进容器的；
 * - 右下角拖动调整大小（能编辑时），不小于放下一个节点的大小；调完由画布写进 layout 的宽高。
 * props 同 NodeFrame，配置按 id 从画布的上下文取。
 */
defineOptions({ name: 'ContainerNode' });

const props = defineProps<{ id: string; data: CanvasNodeData; selected?: boolean }>();

const { t } = useI18n();
const { nodeName } = useNodeNames();
const context = useCanvasContext();
const bridge = useRunBridge();

const node = computed(() => context?.nodes.value.get(props.id) ?? null);
const spec = computed(() => (node.value ? context?.registry.lookup(node.value.type) : undefined));
const kind = computed(() => context?.kind.value ?? 'chat');
const readonly = computed(() => context?.readonly.value ?? true);
const name = computed(() => (node.value ? nodeName(node.value) : props.id));
const run = computed(() => bridge?.view.value?.nodes.get(props.id) ?? null);
const issues = computed(() => context?.issues.value.get(props.id) ?? []);
const stale = computed(() => {
  const changed = context?.staleFields?.value;
  return issues.value.every((issue) => staleKey(changed, keyOfIssue(issue)));
});
</script>

<template>
  <div
    class="container-node"
    :class="{ 'is-selected': selected, 'is-skipped': run?.status === 'skipped' }"
    :data-node="id"
  >
    <Handle
      :id="HANDLE_IN"
      type="target"
      class="container-node__inlet"
      :position="Position.Left"
      :is-connectable="!readonly && spec !== undefined"
    />
    <div class="container-node__header">
      <ElIcon v-if="spec" class="container-node__icon"><component :is="spec.icon" /></ElIcon>
      <span class="container-node__title" :title="name">{{ name }}</span>
      <div class="container-node__card">
        <component :is="spec.card" v-if="spec && node" :node="node" :kind="kind" />
      </div>
      <NodeRunBadge v-if="run" :run="run" />
      <NodeIssueDot v-if="issues.length > 0" :issues="issues" :stale="stale" />
    </div>
    <div class="container-node__body" :title="t(outletLabelKey(HANDLE_BODY))">
      <OutletHandle :outlet-id="HANDLE_BODY" />
    </div>
    <div class="container-node__outlet">
      <OutletHandle :outlet-id="HANDLE_OUT" />
    </div>
    <NodeResizeControl
      v-if="!readonly"
      class="container-node__resize"
      position="bottom-right"
      :min-width="CONTAINER_MIN_SIZE.width"
      :min-height="CONTAINER_MIN_SIZE.height"
    />
  </div>
</template>

<style scoped lang="scss">
.container-node {
  position: relative;
  width: 100%;
  height: 100%;
  font-size: 12px;
  line-height: 20px;
  color: var(--ap-text-secondary);
  background: var(--el-fill-color-extra-light);
  border: 1px solid var(--ap-border-color);
  border-radius: 8px;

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

  // 标题栏和 layout.ts 的 CONTAINER_HEADER（48px）一样高，内部的节点排在它下面
  &__header {
    display: flex;
    gap: 6px;
    align-items: center;
    height: 48px;
    padding: 0 12px;
    font-size: 13px;
    font-weight: 500;
    color: var(--ap-text-primary);
    background: var(--ap-bg-surface);
    border-bottom: 1px solid var(--ap-border-color);
    border-radius: 8px 8px 0 0;
  }

  &__icon {
    flex: none;
    font-size: 16px;
    color: var(--el-color-primary);
  }

  &__title {
    flex: none;
    max-width: 40%;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  &__card {
    flex: 1;
    min-width: 0;
    overflow: hidden;
    font-weight: 400;
  }

  // body 出口在区域里的左上，连接点朝右
  &__body {
    position: absolute;
    top: 64px;
    left: 16px;
    width: 0;
    height: 12px;
  }

  // out 出口落在右边框的正中
  &__outlet {
    position: absolute;
    top: 0;
    right: 0;
    bottom: 0;
    width: 0;
  }

  :deep(.container-node__resize) {
    width: 10px;
    height: 10px;
    background: var(--ap-bg-surface);
    border: 2px solid var(--el-color-primary);
    border-radius: 2px;
  }
}
</style>
