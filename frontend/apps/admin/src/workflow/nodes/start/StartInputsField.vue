<script setup lang="ts">
import FieldDeclEditor from '../../controls/FieldDeclEditor.vue';
import IssueFormItem from '../../controls/IssueFormItem.vue';
import type { GraphOp } from '../../dsl/graph';
import type { FieldDecl } from '../../dsl/types';
import { INPUTS_BASE, START_INPUT_PREFIX, START_INPUT_TYPES, START_RESERVED_NAMES } from './inputs';

/**
 * 开始节点的输入字段（config.inputs）：字段声明的行编辑，类型限 string、number、boolean、array[string]，
 * 名字不能是 query、files，最多 20 个。整个列表的问题（如数量）显示在表格下。
 * 简单表单的「输入字段」一组和画布上的开始节点面板共用。
 */
defineOptions({ name: 'StartInputsField' });

withDefaults(defineProps<{ nodeId: string; inputs?: readonly FieldDecl[] }>(), {
  inputs: () => [],
});

const emit = defineEmits<{ apply: [op: GraphOp] }>();
</script>

<template>
  <IssueFormItem :node-id="nodeId" path="/config/inputs">
    <FieldDeclEditor
      :node-id="nodeId"
      :base="INPUTS_BASE"
      :fields="inputs"
      :types="START_INPUT_TYPES"
      :reserved="START_RESERVED_NAMES"
      :name-prefix="START_INPUT_PREFIX"
      @apply="emit('apply', $event)"
    />
  </IssueFormItem>
</template>
