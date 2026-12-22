<script setup lang="ts">
import { useI18n } from 'vue-i18n';

/**
 * 智能体节点的画布卡片正文（admin-agent-v1.md 第 4.4 节）。M2.1 没有画布，只显示类型名；
 * M2.2 换成摘要：模型名，知识库数、工具数。
 */
defineOptions({ name: 'AgentCard' });

const { t } = useI18n();
</script>

<template>
  <span class="agent-card">{{ t('agentNodes.types.agent') }}</span>
</template>
