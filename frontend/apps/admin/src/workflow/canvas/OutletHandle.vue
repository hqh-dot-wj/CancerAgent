<script setup lang="ts">
import { Handle, Position, useNodeId } from '@xyflow/vue';
import { computed } from 'vue';
import type { NodeType } from '../dsl/types';
import AddNodeMenu from './AddNodeMenu.vue';
import { useCanvasContext } from './context';
import { outletContainer } from './insert';

/**
 * 一个出口：右边框上的连接点（Handle，id 即连线的 source_handle），旁边是「+」。
 * 外框（出口只有一个 out 时）、OutletRow 和容器（ContainerNode）都用它。只读画布、没登记的类型不能连线，
 * 也没有「+」。新节点要放进容器时（容器的 body、容器里节点的出口），「+」只列能放进容器的。
 * 不在画布的节点里（没有 Vue Flow 的上下文）时什么都不画。
 */
defineOptions({ name: 'OutletHandle' });

const props = withDefaults(defineProps<{ outletId: string; connectable?: boolean }>(), {
  connectable: true,
});

const context = useCanvasContext();
const nodeId = useNodeId();

const editable = computed(() => props.connectable && context !== null && !context.readonly.value);
const groups = computed(() => {
  const node = nodeId === null ? undefined : context?.nodes.value.get(nodeId);
  if (!editable.value || !context || !node) {
    return [];
  }
  const inside = outletContainer(context.graph.value, node, props.outletId) !== null;
  return inside ? context.insertableInContainer.value : context.insertable.value;
});

function insert(type: NodeType): void {
  if (nodeId !== null) {
    context?.insertAfter(nodeId, props.outletId, type);
  }
}
</script>

<template>
  <template v-if="context && nodeId !== null">
    <Handle
      :id="outletId"
      type="source"
      class="outlet-handle"
      :position="Position.Right"
      :is-connectable="editable"
    />
    <div v-if="groups.length > 0" class="outlet-handle__add">
      <AddNodeMenu :groups="groups" @pick="insert" />
    </div>
  </template>
</template>

<style scoped lang="scss">
.outlet-handle {
  width: 10px;
  height: 10px;
  background: var(--el-color-primary);
  border: 2px solid var(--ap-bg-surface);
}

// 「+」在连接点外侧；节点悬停、选中或键盘聚焦到它时才露出来
.outlet-handle__add {
  position: absolute;
  top: 50%;
  right: -28px;
  display: flex;
  opacity: 0;
  transform: translateY(-50%);
  transition: opacity 0.15s;

  &:focus-within {
    opacity: 1;
  }
}

:global(.vue-flow__node:hover) .outlet-handle__add,
:global(.vue-flow__node.selected) .outlet-handle__add {
  opacity: 1;
}
</style>
