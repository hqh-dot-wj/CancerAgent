<script setup lang="ts">
import { Refresh } from '@element-plus/icons-vue';
import { ElButton } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import type { AgentIoOut } from '@/api/agents';
import IssueFormItem from '../../controls/IssueFormItem.vue';
import SummaryTags from '../../controls/SummaryTags.vue';
import { outputFieldsOf, sameOutputFields, type SubflowOutputField } from './subflowConfig';

/**
 * 子流程节点的输出（agent-v1.md 第 28.1 节）：列出配置里的 output_fields，旁边是「刷新」（由面板重查
 * 目标当前版本的 io-schema 后写回）。发布校验的 SUBFLOW_OUTPUTS_CHANGED 定位到这一行（/config/output_fields）；
 * 手里的 io-schema 和配置里的对不上时就地先标出来。还没选目标时不能刷新。
 */
defineOptions({ name: 'SubflowOutputs' });

const props = withDefaults(
  defineProps<{
    nodeId: string;
    fields: readonly SubflowOutputField[];
    io?: Pick<AgentIoOut, 'outputs'> | null;
    canRefresh?: boolean;
    refreshing?: boolean;
  }>(),
  { io: null, canRefresh: false, refreshing: false },
);

const emit = defineEmits<{ refresh: [] }>();

const { t } = useI18n();
const stale = computed(
  () => props.io !== null && !sameOutputFields(props.fields, outputFieldsOf(props.io)),
);
const names = computed(() => props.fields.map((field) => field.name));
</script>

<template>
  <IssueFormItem
    :node-id="nodeId"
    path="/config/output_fields"
    :local-error="stale ? t('agentIssues.SUBFLOW_OUTPUTS_CHANGED') : ''"
  >
    <div class="subflow-outputs">
      <SummaryTags class="subflow-outputs__names" :items="names" />
      <!-- 能刷新时交给 ElForm 的 disabled（显式的 false 会盖过它） -->
      <ElButton
        :icon="Refresh"
        :loading="refreshing"
        :disabled="!canRefresh || undefined"
        @click="emit('refresh')"
      >
        {{ t('agentNodes.subflow.refresh') }}
      </ElButton>
    </div>
  </IssueFormItem>
</template>

<style scoped lang="scss">
.subflow-outputs {
  display: flex;
  gap: 8px;
  align-items: center;
  width: 100%;

  &__names {
    flex: 1;
  }
}
</style>
