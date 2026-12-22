<script setup lang="ts">
import { ArrowDown, ArrowUp, Delete, Plus } from '@element-plus/icons-vue';
import { ElButton, ElForm } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import ConditionEditor from '../../controls/ConditionEditor.vue';
import { configOp } from '../../controls/fieldPath';
import IssueFormItem from '../../controls/IssueFormItem.vue';
import { outletLabelKey } from '../../controls/labels';
import type { GraphOp } from '../../dsl/graph';
import { HANDLE_ELSE } from '../../dsl/nodeIo';
import type { Graph, NodeOf } from '../../dsl/types';
import { CASES_MAX, CASES_MIN, casesOf, type IfElseCase, newCase } from './ifElse';
import { moveItem } from './outletIds';

/**
 * 条件分支的配置面板（admin-agent-v1.md 第 4.4 节）：分支列表，每个分支一个 ConditionEditor，可上移、下移、删除，
 * 1–10 个；最后固定一行「否则」。新分支的 id 不和这个节点用过的重复（outletIds.ts）。
 * - 增删、移动分支 emit 整个 cases；分支里的修改由 ConditionEditor 按 cases/<下标>/condition/… 发；
 * - 分支按下标作 key：ConditionEditor 的问题路径带着下标，挂载后不再变；
 * - disabled 时整张表单只读，也不 emit。
 */
defineOptions({ name: 'IfElsePanel' });

const props = defineProps<{
  graph: Graph;
  node: NodeOf<'if_else'>;
  disabled: boolean;
}>();

const emit = defineEmits<{ apply: [op: GraphOp] }>();

const { t } = useI18n();
const cases = computed(() => casesOf(props.node));
const full = computed(() => cases.value.length >= CASES_MAX);
const removable = computed(() => cases.value.length > CASES_MIN);

function apply(op: GraphOp): void {
  if (!props.disabled) {
    emit('apply', op);
  }
}

function setCases(next: readonly IfElseCase[]): void {
  apply(configOp(props.node.id, ['cases'], next));
}

function add(): void {
  setCases([...cases.value, newCase(props.graph, props.node)]);
}

function remove(index: number): void {
  setCases(cases.value.filter((_, at) => at !== index));
}

function move(from: number, to: number): void {
  setCases(moveItem(cases.value, from, to));
}

function leadKey(index: number): string {
  return index === 0 ? 'agentLogic.ifElse.if' : 'agentLogic.ifElse.elseIf';
}
</script>

<template>
  <ElForm class="if-else-panel" label-position="top" :disabled="disabled" @submit.prevent>
    <section v-for="(item, index) in cases" :key="index" class="if-else-panel__case">
      <header class="if-else-panel__head">
        <span class="if-else-panel__lead">{{ t(leadKey(index)) }}</span>
        <ElButton
          link
          :icon="ArrowUp"
          :disabled="index === 0 || undefined"
          :aria-label="t('agentLogic.ifElse.moveUp')"
          :title="t('agentLogic.ifElse.moveUp')"
          @click="move(index, index - 1)"
        />
        <ElButton
          link
          :icon="ArrowDown"
          :disabled="index === cases.length - 1 || undefined"
          :aria-label="t('agentLogic.ifElse.moveDown')"
          :title="t('agentLogic.ifElse.moveDown')"
          @click="move(index, index + 1)"
        />
        <ElButton
          link
          :icon="Delete"
          :disabled="!removable || undefined"
          :aria-label="t('agentLogic.ifElse.remove')"
          :title="t('agentLogic.ifElse.remove')"
          @click="remove(index)"
        />
      </header>
      <ConditionEditor
        :node-id="node.id"
        :graph="graph"
        :base="['cases', index, 'condition']"
        :condition="item.condition"
        @apply="apply"
      />
    </section>
    <p v-if="cases.length === 0" class="if-else-panel__empty">{{ t('agentLogic.ifElse.empty') }}</p>
    <IssueFormItem :node-id="node.id" path="/config/cases">
      <ElButton :icon="Plus" :disabled="full || undefined" @click="add">
        {{ t('agentLogic.ifElse.add') }}
      </ElButton>
    </IssueFormItem>
    <div class="if-else-panel__else">{{ t(outletLabelKey(HANDLE_ELSE)) }}</div>
  </ElForm>
</template>

<style scoped lang="scss">
.if-else-panel {
  &__case {
    padding: 12px 12px 0;
    margin-bottom: 12px;
    border: 1px solid var(--ap-border-color);
    border-radius: var(--el-border-radius-base);
  }

  &__head {
    display: flex;
    gap: 4px;
    align-items: center;
    margin-bottom: 8px;

    :deep(.el-button + .el-button) {
      margin-left: 0;
    }
  }

  &__lead {
    flex: 1;
    font-size: 14px;
    font-weight: 500;
    color: var(--ap-text-primary);
  }

  &__empty {
    margin: 0 0 8px;
    font-size: 14px;
    color: var(--ap-text-secondary);
  }

  &__else {
    padding: 8px 12px;
    font-size: 14px;
    font-weight: 500;
    color: var(--ap-text-primary);
    border: 1px dashed var(--ap-border-color);
    border-radius: var(--el-border-radius-base);
  }
}
</style>
