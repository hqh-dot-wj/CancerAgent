<script setup lang="ts">
import { computed } from 'vue';
import { configPointer, type ConfigPath, type GraphOp } from '../dsl/graph';
import type { Graph } from '../dsl/types';
import { configOp } from './fieldPath';
import IssueFormItem from './IssueFormItem.vue';
import TemplateEditor from './TemplateEditor.vue';

/**
 * 配置里的一个模板字段（回复内容、模板、查询、提示词……）：问题按 /config/<path> 对上，
 * 改动 emit 同一路径的 node.config。trustedOnly 时只能引用 sys.*（系统提示词）。
 * path 挂载后不再变（同 IssueFormItem）。
 */
defineOptions({ name: 'TemplateField' });

const props = withDefaults(
  defineProps<{
    graph: Graph;
    nodeId: string;
    path: ConfigPath;
    label: string;
    value?: string | null;
    multiline?: boolean;
    trustedOnly?: boolean;
    placeholder?: string;
    /** 不给时是模板通用的上限 */
    maxLength?: number;
  }>(),
  { value: '', multiline: false, trustedOnly: false, placeholder: '', maxLength: undefined },
);

const emit = defineEmits<{ apply: [op: GraphOp] }>();

const pointer = computed(() => configPointer(props.path));

function set(value: string): void {
  emit('apply', configOp(props.nodeId, props.path, value));
}
</script>

<template>
  <IssueFormItem :node-id="nodeId" :path="pointer" :label="label">
    <TemplateEditor
      :model-value="value ?? ''"
      :graph="graph"
      :node-id="nodeId"
      :multiline="multiline"
      :trusted-only="trustedOnly"
      :placeholder="placeholder"
      :max-length="maxLength"
      :aria-label="label"
      @update:model-value="set"
    />
  </IssueFormItem>
</template>
