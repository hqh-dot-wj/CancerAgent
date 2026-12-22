<script setup lang="ts">
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import { useKbNames } from '../../controls/kbNames';
import SummaryTags from '../../controls/SummaryTags.vue';
import type { NodeCardProps } from '../spec';

/**
 * 知识检索节点的画布卡片正文（admin-agent-v1.md 第 4.4 节）：前两个知识库的名字，更多时跟一句「等 N 个」。
 * 名字从共用的缓存取（kbNames.ts，同一轮里各卡片的 id 合并去重后一起查），没取到时显示 ID。
 */
defineOptions({ name: 'KnowledgeRetrievalCard' });

const props = defineProps<NodeCardProps<'knowledge_retrieval'>>();

const SHOWN = 2;

const { t } = useI18n();
const ids = computed(() => props.node.config?.kb_ids ?? []);
const shownIds = computed(() => ids.value.slice(0, SHOWN));
const { nameOf } = useKbNames(shownIds);

const names = computed(() => shownIds.value.map(nameOf));
const more = computed(() =>
  ids.value.length > SHOWN ? t('agentNodes.card.moreKbs', { count: ids.value.length }) : '',
);
</script>

<template>
  <SummaryTags :items="names" :more="more" />
</template>
