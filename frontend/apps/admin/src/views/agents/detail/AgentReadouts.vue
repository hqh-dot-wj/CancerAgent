<script setup lang="ts">
import { formatDateTime } from '@agent-platform/shared';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import type { AgentOut } from '@/api/agents';
import StatusTag from '@/components/common/StatusTag.vue';
import { kindKey } from '../list/agentForm';

/**
 * 详情页头下的读数（admin-agent-v1.md 第 1.3 节）：类型、当前版本和发布时间；没发布过时写「未发布」。
 * 发布过、草稿又和当前版本不一致时，末尾标「有未发布的修改」。没发布过时后端也说「有未发布的修改」，
 * 那时整个草稿都没发布，「未发布」已经说明了，不再重复。
 */
defineOptions({ name: 'AgentReadouts' });

const props = defineProps<{
  agent: AgentOut;
  /** 草稿和当前版本不一致；由详情页按智能体和编辑器最近一次加载、保存的结果给出 */
  unpublished: boolean;
}>();

const { t } = useI18n();
const current = computed(() => props.agent.current_version);
</script>

<template>
  <div class="agent-readouts">
    <span class="agent-readouts__value">{{ t(kindKey(agent.kind)) }}</span>
    <template v-if="current">
      <span class="agent-readouts__reading">
        <span class="agent-readouts__label">{{ t('agents.readings.currentVersion') }}</span>
        <span class="agent-readouts__value">{{ t('agents.version', { n: current.version }) }}</span>
      </span>
      <span class="agent-readouts__reading">
        <span class="agent-readouts__label">{{ t('agents.readings.publishedAt') }}</span>
        <span class="agent-readouts__value">{{ formatDateTime(current.published_at) }}</span>
      </span>
      <StatusTag
        v-if="unpublished"
        tone="warning"
        :label="t('agents.readings.unpublishedChanges')"
      />
    </template>
    <StatusTag v-else tone="info" :label="t('agents.unpublished')" />
  </div>
</template>

<style scoped lang="scss">
.agent-readouts {
  display: flex;
  flex-wrap: wrap;
  gap: 8px 24px;
  align-items: center;
  margin: -8px 0 8px;

  &__reading {
    display: flex;
    gap: 6px;
    align-items: baseline;
  }

  &__label {
    font-size: 13px;
    color: var(--ap-text-secondary);
  }

  &__value {
    font-size: 14px;
    font-weight: 500;
    font-variant-numeric: tabular-nums;
    color: var(--ap-text-primary);
  }
}
</style>
