<script setup lang="ts">
import TemplatePreview from '../../controls/TemplatePreview.vue';
import type { NodeCardProps } from '../spec';

/** 回复节点的画布卡片正文（admin-agent-v1.md 第 4.4 节）：回复内容的第一行，占位符显示成标签 */
defineOptions({ name: 'AnswerCard' });

defineProps<NodeCardProps<'answer'>>();
</script>

<template>
  <TemplatePreview :text="node.config?.text ?? ''" />
</template>
