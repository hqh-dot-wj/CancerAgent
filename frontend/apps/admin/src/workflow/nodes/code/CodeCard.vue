<script setup lang="ts">
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import SummaryTags from '../../controls/SummaryTags.vue';
import type { NodeCardProps } from '../spec';
import { languageLabelKey } from './code';

/**
 * 代码节点的画布卡片正文（executor-v1.md 11.1）：语言「Python」，下面是输出名；名字还空着的不列。
 * 出口 out 和失败分支的 error 由外框画。
 */
defineOptions({ name: 'CodeCard' });

const props = defineProps<NodeCardProps<'code'>>();

const { t } = useI18n();

const language = computed(() => {
  const value = props.node.config?.language ?? 'python3';
  const key = languageLabelKey(value);
  return key ? t(key) : value;
});
const names = computed(() =>
  (props.node.config?.outputs ?? []).map((item) => item.name).filter(Boolean),
);
</script>

<template>
  <div class="code-card">
    <span class="code-card__language">{{ language }}</span>
    <SummaryTags :items="names" />
  </div>
</template>

<style scoped lang="scss">
.code-card {
  display: flex;
  flex-direction: column;
  gap: 4px;
  min-width: 0;

  &__language {
    font-size: 12px;
    font-weight: 500;
    line-height: 20px;
    color: var(--ap-text-primary);
  }
}
</style>
