<script setup lang="ts">
import { Delete } from '@element-plus/icons-vue';
import { ElButton, ElCheckbox, ElInput, ElInputNumber, ElOption, ElSelect } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import type { FieldDecl, VarType } from '../dsl/types';
import {
  cleanOptions,
  defaultEditable,
  FIELD_LABEL_MAX_LENGTH,
  FIELD_NAME_MAX_LENGTH,
  FIELD_OPTIONS_MAX,
  maskFieldName,
  type NameProblem,
} from './fieldDecl';
import FieldDefaultInput from './FieldDefaultInput.vue';
import IssueFormItem from './IssueFormItem.vue';
import { varTypeLabelKey } from './labels';

/**
 * 字段声明表格里的一行（FieldDeclEditor 用）。每格是一个 IssueFormItem，问题按
 * <pointer>/<下标>/<列> 对上；可选值、最大长度只对 string 出现。
 */
defineOptions({ name: 'FieldDeclRow' });

const props = withDefaults(
  defineProps<{
    field: FieldDecl;
    nodeId: string;
    /** 这一行的 JSON Pointer，如 /config/inputs/2 */
    pointer: string;
    types: readonly VarType[];
    nameProblem?: NameProblem;
    /** 行数到了下限时为 false，「删除」不可点 */
    removable?: boolean;
  }>(),
  { nameProblem: undefined, removable: true },
);

const emit = defineEmits<{
  change: [key: keyof FieldDecl, value: unknown];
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
  <div class="field-decl-row" role="row">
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
      <FieldDefaultInput
        v-if="defaultEditable(field.type)"
        :type="field.type"
        :model-value="field.default"
        :options="field.options ?? []"
        :max-length="field.max_length ?? null"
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
    <!-- 能删时交给 ElForm 的 disabled（显式的 false 会盖过它） -->
    <ElButton
      class="field-decl-row__remove"
      :icon="Delete"
      text
      :disabled="!removable || undefined"
      :aria-label="t('agentNodes.fieldDecl.remove')"
      :title="t('agentNodes.fieldDecl.remove')"
      @click="emit('remove')"
    />
  </div>
</template>

<style scoped lang="scss">
.field-decl-row {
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
