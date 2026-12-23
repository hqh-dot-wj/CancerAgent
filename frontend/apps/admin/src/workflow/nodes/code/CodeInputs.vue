<script setup lang="ts">
import { Delete, Plus } from '@element-plus/icons-vue';
import { ElButton, ElInput } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import { FIELD_NAME_MAX_LENGTH, maskFieldName, nameProblems } from '../../controls/fieldDecl';
import { configOp } from '../../controls/fieldPath';
import IssueFormItem from '../../controls/IssueFormItem.vue';
import ValueOrRefInput from '../../controls/ValueOrRefInput.vue';
import type { ConfigPath, GraphOp } from '../../dsl/graph';
import type { Graph, NodeOf, ValueOrRef } from '../../dsl/types';
import { CODE_INPUTS_MAX, newCodeInput, PYTHON_KEYWORDS } from './code';

/**
 * 代码节点的输入，0–20 个：每行是参数名（输入掩码同字段名）、取值（ValueOrRefInput，不限类型：
 * Python 的参数不声明类型，常量按已填的值给控件）、删除。名字重复、是 Python 关键字的就地标出
 * （后端报 NAME_DUPLICATE、HANDLE_RESERVED）。改名字、取值只 emit 那一格，增删 emit 整个 inputs；
 * 行按下标作 key，问题路径不变。修改只 emit，disabled 由面板管。
 */
defineOptions({ name: 'CodeInputs' });

const props = defineProps<{ graph: Graph; node: NodeOf<'code'> }>();

const emit = defineEmits<{ apply: [op: GraphOp] }>();

const { t } = useI18n();
const inputs = computed(() => props.node.config?.inputs ?? []);
const full = computed(() => inputs.value.length >= CODE_INPUTS_MAX);
const problems = computed(() => nameProblems(inputs.value, PYTHON_KEYWORDS));

function set(path: ConfigPath, value: unknown): void {
  emit('apply', configOp(props.node.id, ['inputs', ...path], value));
}

function nameError(index: number): string {
  const problem = problems.value.get(index);
  return problem ? t(`agentNodes.fieldDecl.${problem}`) : '';
}

function setName(index: number, raw: string): void {
  const name = maskFieldName(raw);
  if (name !== inputs.value[index]?.name) {
    set([index, 'name'], name);
  }
}

function setValue(index: number, value: ValueOrRef | null): void {
  set([index, 'value'], value);
}

function add(): void {
  set([], [...inputs.value, newCodeInput(inputs.value)]);
}

function remove(index: number): void {
  set(
    [],
    inputs.value.filter((_, at) => at !== index),
  );
}
</script>

<template>
  <div class="code-inputs">
    <div v-for="(item, index) in inputs" :key="index" class="code-inputs__row">
      <IssueFormItem
        :node-id="node.id"
        :path="`/config/inputs/${index}/name`"
        :local-error="nameError(index)"
      >
        <ElInput
          :model-value="item.name ?? ''"
          :maxlength="FIELD_NAME_MAX_LENGTH"
          :placeholder="t('agentNodes.code.inputName')"
          :aria-label="t('agentNodes.code.inputName')"
          @update:model-value="setName(index, $event)"
        />
      </IssueFormItem>
      <IssueFormItem :node-id="node.id" :path="`/config/inputs/${index}/value`">
        <ValueOrRefInput
          :graph="graph"
          :node-id="node.id"
          :type="null"
          :model-value="item.value ?? null"
          :aria-label="t('agentNodes.code.inputValue')"
          @update:model-value="setValue(index, $event)"
        />
      </IssueFormItem>
      <ElButton
        class="code-inputs__remove"
        :icon="Delete"
        text
        :aria-label="t('agentNodes.code.remove')"
        :title="t('agentNodes.code.remove')"
        @click="remove(index)"
      />
    </div>
    <p v-if="inputs.length === 0" class="code-inputs__empty">{{ t('agentNodes.code.noInputs') }}</p>
    <!-- 没满时交给 ElForm 的 disabled（显式的 false 会盖过它） -->
    <ElButton :icon="Plus" :disabled="full || undefined" @click="add">
      {{ t('agentNodes.code.addInput') }}
    </ElButton>
  </div>
</template>

<style scoped lang="scss">
.code-inputs {
  width: 100%;

  &__row {
    display: grid;
    grid-template-columns: minmax(0, 1fr) minmax(0, 1.4fr) 32px;
    gap: 0 8px;
    align-items: start;
  }

  &__row :deep(.el-form-item) {
    margin-bottom: 18px;
  }

  &__remove {
    margin-top: 4px;
  }

  &__empty {
    margin: 0 0 8px;
    font-size: 14px;
    color: var(--ap-text-secondary);
  }
}
</style>
