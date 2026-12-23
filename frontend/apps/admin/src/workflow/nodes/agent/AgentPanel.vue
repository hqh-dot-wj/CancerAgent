<script setup lang="ts">
import { ElForm } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import { useAgentTools } from '@/views/agents/bindings/useAgentTools';
import AdvancedSection from '@/views/agents/build/AdvancedSection.vue';
import AgentToolsSection from '@/views/agents/build/AgentToolsSection.vue';
import KnowledgeSection from '@/views/agents/build/KnowledgeSection.vue';
import PromptSection from '@/views/agents/build/PromptSection.vue';
import SkillsSection from '@/views/agents/build/SkillsSection.vue';
import ToolsSection from '@/views/agents/build/ToolsSection.vue';
import ContextField from '../../controls/ContextField.vue';
import FieldGroup from '../../controls/FieldGroup.vue';
import HistoryTurnsField from '../../controls/HistoryTurnsField.vue';
import ModelField from '../../controls/ModelField.vue';
import type { GraphOp } from '../../dsl/graph';
import type { NodePanelEmits, NodePanelProps } from '../spec';
import { agentModelCapability } from './agentTools';
import { defaultAgentConfig } from './defaults';

/**
 * 智能体节点的配置面板正文（admin-agent-v1.md 第 4.4 节）：同简单表单（第 3.3 节）的各段，按本节点 id 改，
 * 外加「资料」：引用上游知识检索的 result（只列 array[object]），和自带检索的结果合在一起放进资料区。
 * 用户消息两种类型都放在「提示词」里（画布上新建的节点用户消息是空的，要填）；整次运行的上限在流程设置里，
 * 这里没有。修改一律 emit；disabled 时只读，不 emit。换了节点整个面板重建。
 * 「工具」（M2.3）、「技能」（M4.3）要页面提供的绑定上下文（provideAgentTools），没有时不放；
 * 「智能体工具」（M2.4）不要。绑了工具、技能或加了智能体工具时，模型只列能调工具的。
 */
defineOptions({ name: 'AgentPanel' });

const props = defineProps<NodePanelProps<'agent'>>();

const emit = defineEmits<NodePanelEmits>();

const { t } = useI18n();
/** 缺了 config 时按默认值显示（同后端） */
const config = computed(() => props.node.config ?? defaultAgentConfig());
const chat = computed(() => props.graph.kind === 'chat');
const tools = useAgentTools();

function apply(op: GraphOp): void {
  if (!props.disabled) {
    emit('apply', op);
  }
}
</script>

<template>
  <ElForm
    :key="node.id"
    class="agent-panel"
    label-position="top"
    :disabled="disabled"
    @submit.prevent
  >
    <FieldGroup :title="t('agentNodes.groups.model')">
      <ModelField
        :node-id="node.id"
        :model="config.model"
        :fallbacks="config.fallback_models ?? []"
        :capability="agentModelCapability(config)"
        @apply="apply"
      />
    </FieldGroup>
    <FieldGroup :title="t('agentNodes.groups.prompt')">
      <PromptSection :graph="graph" :node-id="node.id" :config="config" show-query @apply="apply" />
      <ContextField :graph="graph" :node-id="node.id" :value="config.context" @apply="apply" />
    </FieldGroup>
    <FieldGroup :title="t('agentNodes.groups.knowledge')">
      <KnowledgeSection :node-id="node.id" :config="config" @apply="apply" />
    </FieldGroup>
    <FieldGroup v-if="tools" :title="t('agentNodes.groups.tools')">
      <ToolsSection :node-id="node.id" :config="config" @apply="apply" />
    </FieldGroup>
    <FieldGroup v-if="tools" :title="t('agentNodes.groups.skills')">
      <SkillsSection :node-id="node.id" :config="config" @apply="apply" />
    </FieldGroup>
    <FieldGroup :title="t('agentNodes.groups.agentTools')">
      <AgentToolsSection :node-id="node.id" :config="config" @apply="apply" />
    </FieldGroup>
    <FieldGroup v-if="chat" :title="t('agentNodes.groups.conversation')">
      <HistoryTurnsField :node-id="node.id" :value="config.history_turns" @apply="apply" />
    </FieldGroup>
    <AdvancedSection
      :graph="graph"
      :node-id="node.id"
      :config="config"
      :show-query="false"
      @apply="apply"
    />
  </ElForm>
</template>
