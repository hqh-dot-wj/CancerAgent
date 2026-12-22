<script setup lang="ts">
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import SummaryTags from '../../controls/SummaryTags.vue';
import type { NodeCardProps } from '../spec';

/**
 * 开始节点的画布卡片正文（admin-agent-v1.md 第 4.4 节）：输入字段名（填了显示名的用显示名），
 * 对话型先列「用户问题」。名字还空着的不列。
 */
defineOptions({ name: 'StartCard' });

const props = defineProps<NodeCardProps<'start'>>();

const { t } = useI18n();

const items = computed(() => {
  const inputs = (props.node.config?.inputs ?? [])
    .filter((field) => field.name)
    .map((field) => field.label.trim() || field.name);
  return props.kind === 'chat' ? [t('agentNodes.card.userQuery'), ...inputs] : inputs;
});
</script>

<template>
  <SummaryTags :items="items" />
</template>
