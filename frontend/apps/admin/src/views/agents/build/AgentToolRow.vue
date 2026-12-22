<script setup lang="ts">
import { Delete } from '@element-plus/icons-vue';
import { ElButton, ElInput } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import IssueFormItem from '@/workflow/controls/IssueFormItem.vue';
import {
  AGENT_TOOL_DESCRIPTION_MAX_LENGTH,
  type AgentToolItem,
  FUNCTION_NAME_MAX_LENGTH,
  maskFunctionName,
} from '@/workflow/nodes/agent/agentTools';
import { agentBrief } from '@/workflow/nodes/subflow/agentIo';
import AgentTargetSelect from '@/workflow/nodes/subflow/AgentTargetSelect.vue';

/**
 * 一个智能体工具（agent-v1.md 第 28.4 节）：目标智能体（同子流程的选择器）、函数名（掩码：小写字母、数字、
 * 下划线，字母开头，最多 32 个字符）、说明（最多 500 个字符，空着时用目标的说明，占位就是它）。
 * 格式、重名、重复的目标由校验报，按 /config/agent_tools/<i>/agent_id、name、description 对上。
 */
defineOptions({ name: 'AgentToolRow' });

type AgentToolKey = keyof AgentToolItem;

const props = defineProps<{
  nodeId: string;
  index: number;
  tool: AgentToolItem;
}>();

const emit = defineEmits<{ update: [key: AgentToolKey, value: string]; remove: [] }>();

const DESCRIPTION_MIN_ROWS = 2;
const DESCRIPTION_MAX_ROWS = 6;
const DESCRIPTION_AUTOSIZE = { minRows: DESCRIPTION_MIN_ROWS, maxRows: DESCRIPTION_MAX_ROWS };

const { t } = useI18n();
const base = computed(() => `/config/agent_tools/${props.index}`);
const descriptionPlaceholder = computed(() => {
  const brief = agentBrief(props.tool.agent_id);
  return brief?.description || brief?.name || t('agentNodes.fields.functionDescription');
});
</script>

<template>
  <section class="agent-tool-row">
    <div class="agent-tool-row__head">
      <IssueFormItem class="agent-tool-row__target" :node-id="nodeId" :path="`${base}/agent_id`">
        <AgentTargetSelect
          :model-value="tool.agent_id"
          :placeholder="t('agentNodes.fields.targetAgent')"
          @update:model-value="emit('update', 'agent_id', $event)"
        />
      </IssueFormItem>
      <ElButton
        class="agent-tool-row__remove"
        :icon="Delete"
        text
        :aria-label="t('agentNodes.agentTools.remove')"
        :title="t('agentNodes.agentTools.remove')"
        @click="emit('remove')"
      />
    </div>
    <IssueFormItem
      :node-id="nodeId"
      :path="`${base}/name`"
      :label="t('agentNodes.fields.functionName')"
    >
      <ElInput
        :model-value="tool.name"
        :maxlength="FUNCTION_NAME_MAX_LENGTH"
        :aria-label="t('agentNodes.fields.functionName')"
        @update:model-value="emit('update', 'name', maskFunctionName($event))"
      />
    </IssueFormItem>
    <IssueFormItem
      :node-id="nodeId"
      :path="`${base}/description`"
      :label="t('agentNodes.fields.functionDescription')"
    >
      <ElInput
        :model-value="tool.description"
        type="textarea"
        :autosize="DESCRIPTION_AUTOSIZE"
        :maxlength="AGENT_TOOL_DESCRIPTION_MAX_LENGTH"
        :placeholder="descriptionPlaceholder"
        :aria-label="t('agentNodes.fields.functionDescription')"
        @update:model-value="emit('update', 'description', $event)"
      />
    </IssueFormItem>
  </section>
</template>

<style scoped lang="scss">
.agent-tool-row {
  padding: 12px 12px 0;
  margin-bottom: 12px;
  border: 1px solid var(--ap-border-color);
  border-radius: var(--el-border-radius-base);

  &__head {
    display: flex;
    gap: 8px;
    align-items: flex-start;
  }

  &__target {
    flex: 1;
    min-width: 0;
  }

  &__remove {
    margin-top: 4px;
  }
}
</style>
