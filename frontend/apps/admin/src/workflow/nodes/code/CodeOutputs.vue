<script setup lang="ts">
import { Delete, Plus } from '@element-plus/icons-vue';
import { ElButton, ElInput, ElOption, ElSelect } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import { FIELD_NAME_MAX_LENGTH, maskFieldName, nameProblems } from '../../controls/fieldDecl';
import { configOp } from '../../controls/fieldPath';
import IssueFormItem from '../../controls/IssueFormItem.vue';
import { varTypeLabelKey } from '../../controls/labels';
import type { ConfigPath, GraphOp } from '../../dsl/graph';
import type { NodeOf, VarType } from '../../dsl/types';
import { CODE_OUTPUT_TYPES, CODE_OUTPUTS_MAX, CODE_RESERVED_OUTPUTS, newCodeOutput } from './code';

/**
 * 代码节点的输出，0–20 个：每行是输出名（输入掩码同字段名）、类型（不含文件类）、删除；下游按输出名引用，
 * 运行时从 main 返回的对象里按名字取。名字重复、用了 error_code、error_message 的就地标出
 * （后端报 NAME_DUPLICATE、HANDLE_RESERVED）。改名字、类型只 emit 那一格，增删 emit 整个 outputs；
 * 行按下标作 key，问题路径不变。修改只 emit，disabled 由面板管。
 */
defineOptions({ name: 'CodeOutputs' });

const props = defineProps<{ node: NodeOf<'code'> }>();

const emit = defineEmits<{ apply: [op: GraphOp] }>();

const { t } = useI18n();
const outputs = computed(() => props.node.config?.outputs ?? []);
const full = computed(() => outputs.value.length >= CODE_OUTPUTS_MAX);
const problems = computed(() => nameProblems(outputs.value, CODE_RESERVED_OUTPUTS));

function set(path: ConfigPath, value: unknown): void {
  emit('apply', configOp(props.node.id, ['outputs', ...path], value));
}

function nameError(index: number): string {
  const problem = problems.value.get(index);
  return problem ? t(`agentNodes.fieldDecl.${problem}`) : '';
}

function setName(index: number, raw: string): void {
  const name = maskFieldName(raw);
  if (name !== outputs.value[index]?.name) {
    set([index, 'name'], name);
  }
}

function setType(index: number, type: VarType): void {
  if (type !== outputs.value[index]?.type) {
    set([index, 'type'], type);
  }
}

function add(): void {
  set([], [...outputs.value, newCodeOutput(outputs.value)]);
}

function remove(index: number): void {
  set(
    [],
    outputs.value.filter((_, at) => at !== index),
  );
}
</script>

<template>
  <div class="code-outputs">
    <div v-for="(item, index) in outputs" :key="index" class="code-outputs__row">
      <IssueFormItem
        :node-id="node.id"
        :path="`/config/outputs/${index}/name`"
        :local-error="nameError(index)"
      >
        <ElInput
          :model-value="item.name ?? ''"
          :maxlength="FIELD_NAME_MAX_LENGTH"
          :placeholder="t('agentNodes.code.outputName')"
          :aria-label="t('agentNodes.code.outputName')"
          @update:model-value="setName(index, $event)"
        />
      </IssueFormItem>
      <IssueFormItem :node-id="node.id" :path="`/config/outputs/${index}/type`">
        <ElSelect
          :model-value="item.type ?? 'string'"
          :aria-label="t('agentNodes.code.outputType')"
          @update:model-value="setType(index, $event)"
        >
          <ElOption
            v-for="type in CODE_OUTPUT_TYPES"
            :key="type"
            :value="type"
            :label="t(varTypeLabelKey(type))"
          />
        </ElSelect>
      </IssueFormItem>
      <ElButton
        class="code-outputs__remove"
        :icon="Delete"
        text
        :aria-label="t('agentNodes.code.remove')"
        :title="t('agentNodes.code.remove')"
        @click="remove(index)"
      />
    </div>
    <p v-if="outputs.length === 0" class="code-outputs__empty">
      {{ t('agentNodes.code.noOutputs') }}
    </p>
    <!-- 没满时交给 ElForm 的 disabled（显式的 false 会盖过它） -->
    <ElButton :icon="Plus" :disabled="full || undefined" @click="add">
      {{ t('agentNodes.code.addOutput') }}
    </ElButton>
  </div>
</template>

<style scoped lang="scss">
.code-outputs {
  width: 100%;

  &__row {
    display: grid;
    grid-template-columns: minmax(0, 1fr) 128px 32px;
    gap: 0 8px;
    align-items: start;
  }

  &__row :deep(.el-form-item) {
    margin-bottom: 18px;
  }

  &__row :deep(.el-select) {
    width: 100%;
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
