<script setup lang="ts">
import { Plus } from '@element-plus/icons-vue';
import { ElButton } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import EmptyState from '@/components/common/EmptyState.vue';
import { configOp } from '@/workflow/controls/fieldPath';
import IssueFormItem from '@/workflow/controls/IssueFormItem.vue';
import type { GraphOp } from '@/workflow/dsl/graph';
import {
  AGENT_TOOLS_MAX,
  type AgentToolItem,
  newAgentTool,
} from '@/workflow/nodes/agent/agentTools';
import AgentToolRow from './AgentToolRow.vue';
import type { AgentConfig } from './simpleShape';

/**
 * 「智能体工具」一组（M2.4，agent-v1.md 第 28.4 节）：智能体节点的 agent_tools，把别的智能体当成一个函数给模型调。
 * 简单表单和画布上智能体节点的面板共用，按 nodeId 改。最多 10 个；增删改整个列表，改字段只改那一格。
 * 列表本身的问题（个数）按 /config/agent_tools 对上，放在「添加」上。
 */
defineOptions({ name: 'AgentToolsSection' });

const props = defineProps<{
  nodeId: string;
  config: AgentConfig;
}>();

const emit = defineEmits<{ apply: [op: GraphOp] }>();

const { t } = useI18n();
const tools = computed(() => props.config.agent_tools ?? []);
const full = computed(() => tools.value.length >= AGENT_TOOLS_MAX);

function setAll(next: readonly AgentToolItem[]): void {
  emit('apply', configOp(props.nodeId, ['agent_tools'], [...next]));
}

function add(): void {
  if (!full.value) {
    setAll([...tools.value, newAgentTool(tools.value)]);
  }
}

function remove(index: number): void {
  setAll(tools.value.filter((_, at) => at !== index));
}

function update(index: number, key: keyof AgentToolItem, value: string): void {
  emit('apply', configOp(props.nodeId, ['agent_tools', index, key], value));
}
</script>

<template>
  <div class="agent-tools-section">
    <AgentToolRow
      v-for="(tool, index) in tools"
      :key="index"
      :node-id="nodeId"
      :index="index"
      :tool="tool"
      @update="(key, value) => update(index, key, value)"
      @remove="remove(index)"
    />
    <EmptyState v-if="tools.length === 0" :text="t('agentNodes.agentTools.empty')" />
    <IssueFormItem :node-id="nodeId" path="/config/agent_tools">
      <!-- 没满时交给 ElForm 的 disabled（显式的 false 会盖过它） -->
      <ElButton :icon="Plus" :disabled="full || undefined" @click="add">
        {{ t('agentNodes.agentTools.add') }}
      </ElButton>
    </IssueFormItem>
  </div>
</template>
