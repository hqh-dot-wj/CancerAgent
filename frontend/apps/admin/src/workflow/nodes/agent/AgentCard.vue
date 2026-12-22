<script setup lang="ts">
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import ModelSummary from '../../controls/ModelSummary.vue';
import SummaryTags from '../../controls/SummaryTags.vue';
import type { NodeCardProps } from '../spec';

/**
 * 智能体节点的画布卡片正文（admin-agent-v1.md 第 4.4 节）：模型名；选了知识库、工具时各一个短标签
 * 「知识库 N」「工具 N」（工具含智能体工具，M2.4）。没配的不显示。
 */
defineOptions({ name: 'AgentCard' });

const props = defineProps<NodeCardProps<'agent'>>();

const { t } = useI18n();

const config = computed(() => props.node.config);
const toolCount = computed(
  () => (config.value?.tool_binding_ids?.length ?? 0) + (config.value?.agent_tools?.length ?? 0),
);
const tags = computed(() => {
  const kbCount = config.value?.knowledge?.kb_ids?.length ?? 0;
  const items: string[] = [];
  if (kbCount > 0) {
    items.push(t('agentNodes.card.knowledgeBases', { count: kbCount }));
  }
  if (toolCount.value > 0) {
    items.push(t('agentNodes.card.tools', { count: toolCount.value }));
  }
  return items;
});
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
