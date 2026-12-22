<script setup lang="ts">
import { Delete } from '@element-plus/icons-vue';
import { ElButton, ElInput } from 'element-plus';
import { useI18n } from 'vue-i18n';
import { FIELD_NAME_MAX_LENGTH, maskFieldName } from '../../controls/fieldDecl';
import IssueFormItem from '../../controls/IssueFormItem.vue';
import VariableSelect from '../../controls/VariableSelect.vue';
import type { Graph, NodeConfigOf, Ref as VarRef } from '../../dsl/types';

/**
 * 结束节点的一行输出：输出名（掩码同字段名）、取值（引用任意类型的变量）、删除。
 * 问题按 pointer（/config/outputs/<i>）下的 name、value 对上；nameError 是表格查出的重名，优先显示。
 * 只剩一行时不能删（结束节点至少一个输出）。
 */
defineOptions({ name: 'EndOutputRow' });

type EndOutput = NonNullable<NodeConfigOf<'end'>['outputs']>[number];

const props = withDefaults(
  defineProps<{
    graph: Graph;
    nodeId: string;
    pointer: string;
    output: EndOutput;
    nameError?: string;
    removable?: boolean;
  }>(),
  { nameError: '', removable: true },
);

const emit = defineEmits<{
  name: [value: string];
  value: [value: VarRef | null];
  remove: [];
}>();

const { t } = useI18n();

function setName(raw: string): void {
  emit('name', maskFieldName(raw));
}

function remove(): void {
  if (props.removable) {
    emit('remove');
  }
}
</script>

<template>
  <div class="end-output-row" role="row">
    <IssueFormItem :node-id="nodeId" :path="`${pointer}/name`" :local-error="nameError">
      <ElInput
        :model-value="output.name"
        :maxlength="FIELD_NAME_MAX_LENGTH"
        :aria-label="t('agentNodes.outputs.name')"
        @update:model-value="setName"
      />
    </IssueFormItem>
    <IssueFormItem :node-id="nodeId" :path="`${pointer}/value`">
      <VariableSelect
        :model-value="output.value ?? null"
        :graph="graph"
        :node-id="nodeId"
        :aria-label="t('agentNodes.outputs.value')"
        @update:model-value="emit('value', $event)"
      />
    </IssueFormItem>
    <!-- 能删时交给 ElForm 的 disabled（显式的 false 会盖过它） -->
    <ElButton
      class="end-output-row__remove"
      :icon="Delete"
      text
      :disabled="!removable || undefined"
      :aria-label="t('agentNodes.outputs.remove')"
      :title="t('agentNodes.outputs.remove')"
      @click="remove"
    />
  </div>
</template>

<style scoped lang="scss">
.end-output-row {
  display: contents;

  :deep(.el-form-item) {
    margin-bottom: 18px;
  }

  &__remove {
    align-self: start;
    margin-top: 4px;
  }
}
</style>
