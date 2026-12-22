<script setup lang="ts">
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import ModelSummary from '../../controls/ModelSummary.vue';
import SummaryTags from '../../controls/SummaryTags.vue';
import type { NodeCardProps } from '../spec';

/** 大模型节点的画布卡片正文（admin-agent-v1.md 第 4.4 节）：模型名；输出格式为 JSON 时一个「JSON」标签 */
defineOptions({ name: 'LlmCard' });

const props = defineProps<NodeCardProps<'llm'>>();

const { t } = useI18n();

const config = computed(() => props.node.config);
const tags = computed(() =>
  config.value?.response_format?.kind === 'json' ? [t('agentNodes.formats.json')] : [],
);
</script>

<template>
  <div class="llm-card">
    <ModelSummary :target="config?.model?.model_or_route" />
    <SummaryTags :items="tags" />
  </div>
</template>

<style scoped lang="scss">
.llm-card {
  display: flex;
  flex-direction: column;
  gap: 4px;
  min-width: 0;
}
</style>
