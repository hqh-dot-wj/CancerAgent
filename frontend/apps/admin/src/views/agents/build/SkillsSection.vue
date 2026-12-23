<script setup lang="ts">
import { computed } from 'vue';
import BindingList from '@/views/agents/bindings/BindingList.vue';
import type { GraphOp } from '@/workflow/dsl/graph';
import { type AgentConfig, skillBindingsOp } from './simpleShape';

/**
 * 「技能」一组（M4.3，store-v1.md 12.3）：智能体节点的 skill_binding_ids，最多 5 个，简单表单和画布上智能体节点
 * 的面板共用。列表、添加、编辑、删除绑定在 BindingList 里，这里只把勾选结果写回 nodeId 这个智能体节点，
 * 需要时同一步换运行框架（skillBindingsOp）。绑定要页面提供的上下文，没有时不放这一组，同「工具」。
 */
defineOptions({ name: 'SkillsSection' });

const props = defineProps<{
  nodeId: string;
  config: AgentConfig;
}>();

const emit = defineEmits<{ apply: [op: GraphOp] }>();

const selected = computed(() => props.config.skill_binding_ids ?? []);

function set(ids: string[]): void {
  emit('apply', skillBindingsOp(props.config, ids, props.nodeId));
}
</script>

<template>
  <BindingList :node-id="nodeId" :selected="selected" kind="skill" @update:selected="set" />
</template>
