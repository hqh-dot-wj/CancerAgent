<script setup lang="ts">
import { useI18n } from 'vue-i18n';

/**
 * 开始节点的画布卡片正文（admin-agent-v1.md 第 4.4 节）。M2.1 没有画布，只显示类型名；
 * M2.2 换成摘要：输入字段名（对话型先列「用户问题」）。
 */
defineOptions({ name: 'StartCard' });

const { t } = useI18n();
</script>

<template>
  <span class="start-card">{{ t('agentNodes.types.start') }}</span>
</template>
