<script setup lang="ts">
import { Plus } from '@element-plus/icons-vue';
import { ElButton } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import { nameProblems, uniqueFieldName } from '../../controls/fieldDecl';
import { configOp } from '../../controls/fieldPath';
import { type ConfigPath, configPointer, type GraphOp } from '../../dsl/graph';
import type { Graph, NodeOf, VarType } from '../../dsl/types';
import {
  fieldsOf,
  HUMAN_INPUT_FIELD_PREFIX,
  HUMAN_INPUT_FIELD_TYPES,
  HUMAN_INPUT_FIELDS_MAX,
  HUMAN_INPUT_RESERVED_NAMES,
  type HumanInputField,
  newHumanField,
  retypeHumanField,
} from './humanInput';
import HumanInputFieldRow from './HumanInputFieldRow.vue';

/**
 * 人工输入的表单字段（admin-agent-v1.md 第 4.4 节）：行编辑同字段声明（FieldDeclEditor），0–20 个，
 * 类型限 string、number、boolean、array[string]，名字不能叫 action；默认值可以引用变量。
 * FieldDeclEditor 的默认值只收常量，这里另写一份行，列和样式同它。
 * 改一格 emit 这一格（fields/<下标>/<列>）；增删行、换类型 emit 整行或整个列表。
 */
defineOptions({ name: 'HumanInputFields' });

const props = defineProps<{
  graph: Graph;
  node: NodeOf<'human_input'>;
}>();

const emit = defineEmits<{ apply: [op: GraphOp] }>();

const BASE: ConfigPath = ['fields'];
const COLUMNS = ['name', 'label', 'type', 'required', 'default', 'options', 'maxLength'] as const;

const { t } = useI18n();
const fields = computed(() => fieldsOf(props.node));
const problems = computed(() => nameProblems(fields.value, HUMAN_INPUT_RESERVED_NAMES));
const full = computed(() => fields.value.length >= HUMAN_INPUT_FIELDS_MAX);

function apply(path: ConfigPath, value: unknown): void {
  emit('apply', configOp(props.node.id, [...BASE, ...path], value));
}

function add(): void {
  const name = uniqueFieldName(HUMAN_INPUT_FIELD_PREFIX, fields.value);
  apply([], [...fields.value, newHumanField(name, HUMAN_INPUT_FIELD_TYPES[0] ?? 'string')]);
}

function remove(index: number): void {
  apply(
    [],
    fields.value.filter((_, at) => at !== index),
  );
}

function change(index: number, key: keyof HumanInputField, value: unknown): void {
  apply([index, key], value);
}

function retype(index: number, type: VarType): void {
  const field = fields.value[index];
  if (field) {
    apply([index], retypeHumanField(field, type));
  }
}
</script>

<template>
  <div class="human-input-fields">
    <div v-if="fields.length > 0" class="human-input-fields__grid" role="table">
      <div v-for="key in COLUMNS" :key="key" class="human-input-fields__head" role="columnheader">
        {{ t(`agentNodes.fieldDecl.${key}`) }}
      </div>
      <span class="human-input-fields__head" />
      <HumanInputFieldRow
        v-for="(field, index) in fields"
        :key="index"
        :graph="graph"
        :node-id="node.id"
        :field="field"
        :pointer="configPointer([...BASE, index])"
        :types="HUMAN_INPUT_FIELD_TYPES"
        :name-problem="problems.get(index)"
        @change="(key, value) => change(index, key, value)"
        @retype="retype(index, $event)"
        @remove="remove(index)"
      />
    </div>
    <p v-else class="human-input-fields__empty">{{ t('agentNodes.fieldDecl.empty') }}</p>
    <!-- 没满时交给 ElForm 的 disabled（显式的 false 会盖过它） -->
    <ElButton :icon="Plus" :disabled="full || undefined" @click="add">
      {{ t('agentNodes.fieldDecl.add') }}
    </ElButton>
  </div>
</template>

<style scoped lang="scss">
.human-input-fields {
  width: 100%;
  overflow-x: auto;

  &__grid {
    display: grid;
    grid-template-columns:
      minmax(120px, 1.2fr) minmax(100px, 1fr) 120px 48px minmax(160px, 1.2fr)
      minmax(120px, 1fr) 96px 32px;
    gap: 0 8px;
    min-width: 800px;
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
