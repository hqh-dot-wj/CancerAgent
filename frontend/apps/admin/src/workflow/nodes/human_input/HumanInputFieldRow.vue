<script setup lang="ts">
import { Delete } from '@element-plus/icons-vue';
import { ElButton, ElCheckbox, ElInput, ElInputNumber, ElOption, ElSelect } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import {
  cleanOptions,
  FIELD_LABEL_MAX_LENGTH,
  FIELD_NAME_MAX_LENGTH,
  FIELD_OPTIONS_MAX,
  maskFieldName,
  type NameProblem,
} from '../../controls/fieldDecl';
import IssueFormItem from '../../controls/IssueFormItem.vue';
import { varTypeLabelKey } from '../../controls/labels';
import ValueOrRefInput from '../../controls/ValueOrRefInput.vue';
import type { Graph, VarType } from '../../dsl/types';
import type { HumanInputField } from './humanInput';

/**
 * 人工输入的表单字段里的一行（HumanInputFields 用）：列同字段声明（FieldDeclRow），
 * 只是默认值用 ValueOrRefInput，可以是常量也可以引用变量。每格是一个 IssueFormItem，问题按
 * <pointer>/<列> 对上；可选值、最大长度只对 string 出现。
 */
defineOptions({ name: 'HumanInputFieldRow' });

const props = defineProps<{
  graph: Graph;
  nodeId: string;
  field: HumanInputField;
  /** 这一行的 JSON Pointer，如 /config/fields/2 */
  pointer: string;
  types: readonly VarType[];
  nameProblem?: NameProblem;
}>();

const emit = defineEmits<{
  change: [key: keyof HumanInputField, value: unknown];
  retype: [type: VarType];
  remove: [];
}>();

const MAX_LENGTH_MIN = 1;

const { t } = useI18n();
const isString = computed(() => props.field.type === 'string');
const nameError = computed(() =>
  props.nameProblem ? t(`agentNodes.fieldDecl.${props.nameProblem}`) : '',
);
/** 当前类型不在可选范围里（手写的图）时也列出来，免得显示成原文 */
const typeChoices = computed(() =>
  props.types.includes(props.field.type) ? props.types : [...props.types, props.field.type],
);

function column(key: string): string {
  return `${props.pointer}/${key}`;
}

function setOptions(values: string[]): void {
  emit('change', 'options', cleanOptions(values));
}
</script>

<template>
  <div class="human-input-field" role="row">
    <IssueFormItem :node-id="nodeId" :path="column('name')" :local-error="nameError">
      <ElInput
        :model-value="field.name"
        :maxlength="FIELD_NAME_MAX_LENGTH"
        :aria-label="t('agentNodes.fieldDecl.name')"
        @update:model-value="emit('change', 'name', maskFieldName($event))"
      />
    </IssueFormItem>
    <IssueFormItem :node-id="nodeId" :path="column('label')">
      <ElInput
        :model-value="field.label"
        :maxlength="FIELD_LABEL_MAX_LENGTH"
        :aria-label="t('agentNodes.fieldDecl.label')"
        @update:model-value="emit('change', 'label', $event)"
      />
    </IssueFormItem>
    <IssueFormItem :node-id="nodeId" :path="column('type')">
      <ElSelect
        :model-value="field.type"
        :aria-label="t('agentNodes.fieldDecl.type')"
        @update:model-value="emit('retype', $event)"
      >
        <ElOption
          v-for="type in typeChoices"
          :key="type"
          :value="type"
          :label="t(varTypeLabelKey(type))"
        />
      </ElSelect>
    </IssueFormItem>
    <IssueFormItem :node-id="nodeId" :path="column('required')">
      <ElCheckbox
        :model-value="field.required"
        :aria-label="t('agentNodes.fieldDecl.required')"
        @update:model-value="emit('change', 'required', Boolean($event))"
      />
    </IssueFormItem>
    <IssueFormItem :node-id="nodeId" :path="column('default')">
      <ValueOrRefInput
        :graph="graph"
        :node-id="nodeId"
        :type="field.type"
        :model-value="field.default ?? null"
        :aria-label="t('agentNodes.fieldDecl.default')"
        @update:model-value="emit('change', 'default', $event)"
      />
    </IssueFormItem>
    <IssueFormItem :node-id="nodeId" :path="column('options')">
      <ElSelect
        v-if="isString"
        :model-value="field.options ?? []"
        multiple
        filterable
        allow-create
        default-first-option
        collapse-tags
        collapse-tags-tooltip
        :reserve-keyword="false"
        :multiple-limit="FIELD_OPTIONS_MAX"
        :placeholder="''"
        :aria-label="t('agentNodes.fieldDecl.options')"
        @update:model-value="setOptions"
      />
    </IssueFormItem>
    <IssueFormItem :node-id="nodeId" :path="column('max_length')">
      <ElInputNumber
        v-if="isString"
        :model-value="field.max_length ?? null"
        :min="MAX_LENGTH_MIN"
        :value-on-clear="null"
        :controls="false"
        :placeholder="t('agentNodes.values.unlimited')"
        :aria-label="t('agentNodes.fieldDecl.maxLength')"
        @change="emit('change', 'max_length', $event ?? null)"
      />
    </IssueFormItem>
    <ElButton
      class="human-input-field__remove"
      :icon="Delete"
      text
      :aria-label="t('agentNodes.fieldDecl.remove')"
      :title="t('agentNodes.fieldDecl.remove')"
      @click="emit('remove')"
    />
  </div>
</template>

<style scoped lang="scss">
.human-input-field {
  display: contents;

  :deep(.el-form-item) {
    margin-bottom: 18px;
  }

  :deep(.el-select),
  :deep(.el-input-number) {
    width: 100%;
  }

  &__remove {
    align-self: start;
    margin-top: 4px;
  }
}
</style>
