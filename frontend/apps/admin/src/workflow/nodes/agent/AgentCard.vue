<script setup lang="ts">
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import ModelSummary from '../../controls/ModelSummary.vue';
import SummaryTags from '../../controls/SummaryTags.vue';
import type { NodeCardProps } from '../spec';

/**
 * 智能体节点的画布卡片正文（admin-agent-v1.md 第 4.4 节）：模型名；选了知识库、工具、技能时各一个短标签
 * 「知识库 N」「工具 N」（含智能体工具，M2.4）「技能 N」。没配的不显示。
 */
defineOptions({ name: 'AgentCard' });

const props = defineProps<NodeCardProps<'agent'>>();

const { t } = useI18n();

const config = computed(() => props.node.config);
const toolCount = computed(
  () => (config.value?.tool_binding_ids?.length ?? 0) + (config.value?.agent_tools?.length ?? 0),
);
const tags = computed(() =>
  [
    { key: 'agentNodes.card.knowledgeBases', count: config.value?.knowledge?.kb_ids?.length ?? 0 },
    { key: 'agentNodes.card.tools', count: toolCount.value },
    { key: 'agentNodes.card.skills', count: config.value?.skill_binding_ids?.length ?? 0 },
  ]
    .filter(({ count }) => count > 0)
    .map(({ key, count }) => t(key, { count })),
);
</script>

<template>
  <div class="agent-card">
    <ModelSummary :target="config?.model?.model_or_route" />
    <SummaryTags :items="tags" />
  </div>
</template>

<style scoped lang="scss">
.agent-card {
  display: flex;
  flex-direction: column;
  gap: 4px;
  min-width: 0;
}
</style>
