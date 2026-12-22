<script setup lang="ts">
import { Refresh } from '@element-plus/icons-vue';
import { ElButton } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import type { BindingOperationOut } from '@/api/toolBindings';
import IssueFormItem from '../../controls/IssueFormItem.vue';
import SummaryTags from '../../controls/SummaryTags.vue';
import { outputFieldsOf, sameOutputFields, type ToolOutputField } from './outputFields';

/**
 * 工具节点的输出字段（admin-agent-v1.md 第 17 节）：列出配置里的 output_fields，旁边是「刷新输出」
 * （由面板重拉绑定、按操作现在的 output_schema 重算后写回）。发布校验的 TOOL_OUTPUTS_CHANGED 定位到这一行
 * （/config/output_fields）；手里的操作结构算出来的和配置里的对不上时就地先标出来。
 * 不知道操作的结构（没选、绑定没拉回来）时不能刷新。
 */
defineOptions({ name: 'ToolOutputs' });

const props = withDefaults(
  defineProps<{
    nodeId: string;
    fields: readonly ToolOutputField[];
    operation?: Pick<BindingOperationOut, 'output_schema'> | null;
    refreshing?: boolean;
  }>(),
  { operation: null, refreshing: false },
);

const emit = defineEmits<{ refresh: [] }>();

const { t } = useI18n();
const stale = computed(
  () =>
    props.operation !== null &&
    !sameOutputFields(props.fields, outputFieldsOf(props.operation.output_schema)),
);
const names = computed(() => props.fields.map((field) => field.name));
</script>

<template>
  <IssueFormItem
    :node-id="nodeId"
    path="/config/output_fields"
    :local-error="stale ? t('agentIssues.TOOL_OUTPUTS_CHANGED') : ''"
  >
    <div class="tool-outputs">
      <SummaryTags class="tool-outputs__names" :items="names" />
      <!-- 能刷新时交给 ElForm 的 disabled（显式的 false 会盖过它） -->
      <ElButton
        :icon="Refresh"
        :loading="refreshing"
        :disabled="operation === null || undefined"
        @click="emit('refresh')"
      >
        {{ t('agentNodes.tool.refresh') }}
      </ElButton>
    </div>
  </IssueFormItem>
</template>

<style scoped lang="scss">
.tool-outputs {
  display: flex;
  gap: 8px;
  align-items: center;
  width: 100%;

  &__names {
    flex: 1;
  }
}
</style>
