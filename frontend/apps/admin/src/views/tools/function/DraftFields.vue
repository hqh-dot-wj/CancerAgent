<script setup lang="ts">
import { ElFormItem, ElInput, ElRadioButton, ElRadioGroup, ElSwitch } from 'element-plus';
import { useI18n } from 'vue-i18n';
import CodeField from '@/components/code/CodeField.vue';
import type { CodeMark } from '@/components/code/issueMarks';
import { pointerSegments } from '@/components/code/jsonPointer';
import TagListInput from '@/components/common/TagListInput.vue';
import {
  DOMAIN_MAX_LENGTH,
  DOMAINS_MAX,
  type DraftField,
  type DraftForm,
  type FieldIssue,
  FUNCTION_DESCRIPTION_MAX_LENGTH,
  issueText,
  maskOperation,
  MEMORY_TIERS,
  memoryOf,
  OPERATION_MAX_LENGTH,
  SCHEMA_FIELDS,
  SCHEMA_MAX_LENGTH,
  type SchemaField,
} from './functionForm';

/**
 * 「代码」页签右边的字段（executor-v1.md 10.1、11.3）：操作名、说明、三份 schema（JSON 编辑器）、允许的域名、
 * 内存档、副作用。操作名第一次发布后只读。问题挂在各字段下；schema 的问题还按路径标在编辑器里，
 * 参数 schema 下面列出「从代码生成」的 warnings。改动 emit update，由页签写回表单。
 */
defineOptions({ name: 'DraftFields' });

const props = defineProps<{
  form: DraftForm;
  issues: readonly FieldIssue[];
  warnings: readonly string[];
  /** 发布过以后操作名只读 */
  operationLocked: boolean;
  /** 整个表单只读（TagListInput 不跟着 ElForm 的 disabled） */
  readonly: boolean;
}>();

const emit = defineEmits<{ update: [patch: Partial<DraftForm>] }>();

const { t } = useI18n();

function issuesOf(field: DraftField): FieldIssue[] {
  return props.issues.filter((issue) => issue.field === field);
}

/** 允许的域名的问题指向第几项（/2），写成那一项的域名 */
function domainIssue(issue: FieldIssue): string {
  const [index] = pointerSegments(issue.pointer);
  const domain = index === undefined ? undefined : props.form.allowed_domains[Number(index)];
  return domain
    ? t('tools.function.issue', { path: domain, message: issue.message })
    : issueText(issue);
}

function errorOf(field: DraftField): string {
  return issuesOf(field)
    .map((issue) => (field === 'allowed_domains' ? domainIssue(issue) : issueText(issue)))
    .join('；');
}

function marksOf(field: SchemaField): CodeMark[] {
  return issuesOf(field).map((issue) => ({ pointer: issue.pointer, message: issue.message }));
}

function setSchema(field: SchemaField, value: string): void {
  const patch: Partial<DraftForm> = {};
  patch[field] = value;
  emit('update', patch);
}
</script>

<template>
  <div class="draft-fields">
    <ElFormItem
      :label="t('tools.function.fields.operation')"
      :error="errorOf('operation')"
      required
    >
      <ElInput
        :model-value="form.operation"
        name="operation"
        autocomplete="off"
        :maxlength="OPERATION_MAX_LENGTH"
        :disabled="operationLocked || undefined"
        @update:model-value="emit('update', { operation: maskOperation($event) })"
      />
    </ElFormItem>
    <ElFormItem :label="t('tools.function.fields.description')" :error="errorOf('description')">
      <ElInput
        :model-value="form.description"
        name="description"
        type="textarea"
        :autosize="{ minRows: 2, maxRows: 6 }"
        :maxlength="FUNCTION_DESCRIPTION_MAX_LENGTH"
        @update:model-value="emit('update', { description: $event })"
      />
    </ElFormItem>
    <ElFormItem
      v-for="field in SCHEMA_FIELDS"
      :key="field"
      :label="t(`tools.function.fields.${field}`)"
      :error="errorOf(field)"
      :show-message="false"
    >
      <CodeField
        :model-value="form[field]"
        :label="t(`tools.function.fields.${field}`)"
        language="json"
        :max-length="SCHEMA_MAX_LENGTH"
        :marks="marksOf(field)"
        @update:model-value="setSchema(field, $event)"
      />
      <ul v-if="issuesOf(field).length > 0" class="draft-fields__issues" role="alert">
        <li v-for="(issue, index) in issuesOf(field)" :key="index">{{ issueText(issue) }}</li>
      </ul>
      <ul v-if="field === 'input_schema' && warnings.length > 0" class="draft-fields__warnings">
        <li v-for="(warning, index) in warnings" :key="index">{{ warning }}</li>
      </ul>
    </ElFormItem>
    <ElFormItem
      :label="t('tools.function.fields.allowed_domains')"
      :error="errorOf('allowed_domains')"
    >
      <TagListInput
        :model-value="form.allowed_domains"
        name="allowed_domains"
        :max="DOMAINS_MAX"
        :max-length="DOMAIN_MAX_LENGTH"
        :placeholder="t('tools.function.domainPlaceholder')"
        :disabled="readonly"
        @update:model-value="emit('update', { allowed_domains: $event })"
      />
    </ElFormItem>
    <ElFormItem :label="t('tools.function.fields.memory_mb')" :error="errorOf('memory_mb')">
      <ElRadioGroup
        :model-value="form.memory_mb"
        name="memory_mb"
        @update:model-value="emit('update', { memory_mb: memoryOf(Number($event)) })"
      >
        <ElRadioButton v-for="tier in MEMORY_TIERS" :key="tier" :value="tier">
          {{ t('tools.function.memory', { n: tier }) }}
        </ElRadioButton>
      </ElRadioGroup>
    </ElFormItem>
    <ElFormItem :label="t('tools.function.fields.side_effect')" :error="errorOf('side_effect')">
      <ElSwitch
        :model-value="form.side_effect"
        name="side_effect"
        :aria-label="t('tools.function.fields.side_effect')"
        @update:model-value="emit('update', { side_effect: Boolean($event) })"
      />
    </ElFormItem>
  </div>
</template>

<style scoped lang="scss">
.draft-fields {
  display: flex;
  flex-direction: column;

  &__issues,
  &__warnings {
    width: 100%;
    padding-left: 18px;
    margin: 4px 0 0;
    font-size: 12px;
    line-height: 1.6;
  }

  &__issues {
    color: var(--el-color-danger);
  }

  &__warnings {
    color: var(--el-color-warning-dark-2);
  }
}
</style>
