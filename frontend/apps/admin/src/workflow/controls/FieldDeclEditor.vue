<script setup lang="ts">
import { Plus } from '@element-plus/icons-vue';
import { ElButton } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import { type ConfigPath, configPointer, type GraphOp } from '../dsl/graph';
import type { FieldDecl, VarType } from '../dsl/types';
import { FIELD_DECL_MAX } from './bounds';
import { nameProblems, newFieldDecl, retypeField, uniqueFieldName } from './fieldDecl';
import FieldDeclRow from './FieldDeclRow.vue';
import { configOp } from './fieldPath';

/**
 * 字段声明的行编辑（admin-agent-v1.md 第 4.5 节）：列为名字、显示名、类型、必填、默认值、
 * 可选值（只对 string）、最大长度（只对 string）。名字用输入掩码，重名、保留名就地标红；
 * 能用的类型、保留名、上下限由调用方给（开始节点：string、number、boolean、array[string]，
 * 保留 query、files，最多 20 个；参数提取：至少 1 个）。到上限后「添加」不可点，到下限后「删除」不可点。
 * 改一格 emit 这一格的 node.config 操作；增删行、换类型 emit 整行或整个列表。
 */
defineOptions({ name: 'FieldDeclEditor' });

const props = withDefaults(
  defineProps<{
    nodeId: string;
    /** 字段列表在 config 里的路径，如 ['inputs'] */
    base: ConfigPath;
    fields: readonly FieldDecl[];
    types: readonly VarType[];
    reserved?: readonly string[];
    max?: number;
    /** 最少几行：行数到这里时「删除」不可点；默认 0（可以删光） */
    min?: number;
    /** 新建行的名字前缀：input_1、input_2…… */
    namePrefix?: string;
  }>(),
  { reserved: () => [], max: FIELD_DECL_MAX, min: 0, namePrefix: 'field' },
);

const emit = defineEmits<{ apply: [op: GraphOp] }>();

const { t } = useI18n();
const problems = computed(() => nameProblems(props.fields, props.reserved));
const full = computed(() => props.fields.length >= props.max);
const atMin = computed(() => props.fields.length <= props.min);
const COLUMNS = ['name', 'label', 'type', 'required', 'default', 'options', 'maxLength'] as const;

function apply(path: ConfigPath, value: unknown): void {
  emit('apply', configOp(props.nodeId, [...props.base, ...path], value));
}

function add(): void {
  const type = props.types[0] ?? 'string';
  const field = newFieldDecl(uniqueFieldName(props.namePrefix, props.fields), type);
  apply([], [...props.fields, field]);
}

function remove(index: number): void {
  if (atMin.value) {
    return;
  }
  apply(
    [],
    props.fields.filter((_, at) => at !== index),
  );
}

function retype(index: number, type: VarType): void {
  const field = props.fields[index];
  if (field) {
    apply([index], retypeField(field, type));
  }
}
</script>

<template>
  <div class="field-decl">
    <div v-if="fields.length > 0" class="field-decl__grid" role="table">
      <div v-for="key in COLUMNS" :key="key" class="field-decl__head" role="columnheader">
        {{ t(`agentNodes.fieldDecl.${key}`) }}
      </div>
      <span class="field-decl__head" />
      <FieldDeclRow
        v-for="(field, index) in fields"
        :key="index"
        :field="field"
        :node-id="nodeId"
        :pointer="configPointer([...base, index])"
        :types="types"
        :name-problem="problems.get(index)"
        :removable="!atMin"
        @change="(key, value) => apply([index, key], value)"
        @retype="retype(index, $event)"
        @remove="remove(index)"
      />
    </div>
    <p v-else class="field-decl__empty">{{ t('agentNodes.fieldDecl.empty') }}</p>
    <!-- 没满时交给 ElForm 的 disabled（显式的 false 会盖过它） -->
    <ElButton :icon="Plus" :disabled="full || undefined" @click="add">
      {{ t('agentNodes.fieldDecl.add') }}
    </ElButton>
  </div>
</template>

<style scoped lang="scss">
.field-decl {
  width: 100%;
  overflow-x: auto;

  &__grid {
    display: grid;
    grid-template-columns:
      minmax(120px, 1.2fr) minmax(100px, 1fr) 120px 48px minmax(120px, 1fr)
      minmax(120px, 1fr) 96px 32px;
    gap: 0 8px;
    min-width: 760px;
  }

  &__head {
    padding-bottom: 4px;
    font-size: 12px;
    line-height: 20px;
    color: var(--ap-text-secondary);
  }

  &__empty {
    margin: 0 0 8px;
    font-size: 14px;
    color: var(--ap-text-secondary);
  }
}
</style>
