<script setup lang="ts">
import { useI18n } from 'vue-i18n';

/**
 * 结束节点的画布卡片正文（admin-agent-v1.md 第 4.4 节）。M2.1 没有画布，只显示类型名；
 * M2.2 换成摘要：输出名。
 */
defineOptions({ name: 'EndCard' });

const { t } = useI18n();
</script>

<template>
  <span class="end-card">{{ t('agentNodes.types.end') }}</span>
</template>
