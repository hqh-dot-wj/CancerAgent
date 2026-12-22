<script setup lang="ts">
import { Delete } from '@element-plus/icons-vue';
import { ElButton, ElInput, ElOption, ElSelect } from 'element-plus';
import { useI18n } from 'vue-i18n';
import { FIELD_NAME_MAX_LENGTH, maskFieldName } from '../../controls/fieldDecl';
import IssueFormItem from '../../controls/IssueFormItem.vue';
import { varTypeLabelKey } from '../../controls/labels';
import ValueOrRefInput from '../../controls/ValueOrRefInput.vue';
import type { Graph, ValueOrRef, VarType } from '../../dsl/types';
import { LOOP_VARIABLE_TYPES, type LoopVariable } from './loop';

/**
 * 循环变量的一行：名字（输入掩码同字段声明）、类型（不含文件类）、删除；下一行是初值（ValueOrRefInput，
 * 候选是循环节点自己能引用的）。各格是一个 IssueFormItem，问题按 <pointer>/name、/type、/initial 对上；
 * 重名、保留名由面板就地查出来，显示在名字下。改动只 emit。
 */
defineOptions({ name: 'LoopVariableRow' });

const props = defineProps<{
  graph: Graph;
  nodeId: string;
  /** 这一行的 JSON Pointer，如 /config/variables/2 */
  pointer: string;
  item: LoopVariable;
  nameError: string;
}>();

const emit = defineEmits<{
  name: [name: string];
  type: [type: VarType];
  initial: [value: ValueOrRef | null];
  remove: [];
}>();

const { t } = useI18n();

function setName(raw: string): void {
  const name = maskFieldName(raw);
  if (name !== props.item.name) {
    emit('name', name);
  }
}

function setType(type: VarType): void {
  if (type !== props.item.type) {
    emit('type', type);
  }
}
</script>

<template>
  <div class="loop-variable-row">
    <IssueFormItem
      :node-id="nodeId"
      :path="`${pointer}/name`"
      :local-error="nameError"
      class="loop-variable-row__name"
    >
      <ElInput
        :model-value="item.name ?? ''"
        :maxlength="FIELD_NAME_MAX_LENGTH"
        :placeholder="t('agentContainers.loop.variable.name')"
        :aria-label="t('agentContainers.loop.variable.name')"
        @update:model-value="setName"
      />
    </IssueFormItem>
    <IssueFormItem :node-id="nodeId" :path="`${pointer}/type`" class="loop-variable-row__type">
      <ElSelect
        :model-value="item.type ?? 'string'"
        :aria-label="t('agentContainers.loop.variable.type')"
        @update:model-value="setType"
      >
        <ElOption
          v-for="type in LOOP_VARIABLE_TYPES"
          :key="type"
          :value="type"
          :label="t(varTypeLabelKey(type))"
        />
      </ElSelect>
    </IssueFormItem>
    <ElButton
      class="loop-variable-row__remove"
      :icon="Delete"
      text
      :aria-label="t('agentContainers.loop.removeVariable')"
      :title="t('agentContainers.loop.removeVariable')"
      @click="emit('remove')"
    />
    <IssueFormItem
      :node-id="nodeId"
      :path="`${pointer}/initial`"
      class="loop-variable-row__initial"
    >
      <ValueOrRefInput
        :graph="graph"
        :node-id="nodeId"
        :type="item.type ?? 'string'"
        :model-value="item.initial ?? null"
        :aria-label="t('agentContainers.loop.variable.initial')"
        @update:model-value="emit('initial', $event)"
      />
    </IssueFormItem>
  </div>
</template>

<style scoped lang="scss">
.loop-variable-row {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 112px 32px;
  gap: 0 8px;
  align-items: start;

  & + & {
    padding-top: 12px;
    border-top: 1px solid var(--ap-border-color);
  }

  &__initial {
    grid-column: 1 / span 2;
  }

  &__remove {
    margin-top: 4px;
  }

  :deep(.el-select) {
    width: 100%;
  }
}
</style>
