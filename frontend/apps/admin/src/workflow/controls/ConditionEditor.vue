<script setup lang="ts">
import { Plus } from '@element-plus/icons-vue';
import { ElButton } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import { type ConfigPath, configPointer, type GraphOp } from '../dsl/graph';
import type {
  CompareOp,
  Condition,
  ConditionItem,
  Graph,
  Ref as VariableRef,
  ValueOrRef,
  VarType,
} from '../dsl/types';
import ConditionRow from './ConditionRow.vue';
import {
  CONDITION_ITEMS_MAX,
  CONDITION_ITEMS_MIN,
  newConditionItem,
  sameRef,
  toggledLogic,
  withLeft,
  withOp,
} from './conditionRules';
import { configOp } from './fieldPath';
import IssueFormItem from './IssueFormItem.vue';
import { useVariableScope } from './variableScope';

/**
 * 条件编辑器（admin-agent-v1.md 第 4.5 节，agent-v1.md 第 2.7 节）：一组比较，1–10 行，多行时左侧一个
 * 「且 / 或」切换，整组一个值。每行：左边选变量，运算符只列左边类型能用的，右边按类型给输入、可换成变量。
 * - base 是条件在节点 config 里的路径（条件分支是 ['cases', 下标, 'condition']，循环是 ['break_condition']）；
 * - 左边的候选和类型按 useVariableScope 取：默认是 nodeId 能引用的，循环的结束条件包在 BodyScope 里；
 * - 改右边只 emit 右边这一格；换左边、运算符时整行换掉：运算符不适用于新类型时换成第一个，右边的类型变了就清空，
 *   清除左边时整行清空；
 * - 问题按 <base>/items/<行>/left、/op、/right 对到格子，<base>/items（一行都没有）显示在「添加条件」下；
 * - 行按下标对问题，挂载后路径不再变：调用方要让同一个实例的 base 不变（按下标作 key）。
 */
defineOptions({ name: 'ConditionEditor' });

const props = withDefaults(
  defineProps<{
    nodeId: string;
    graph: Graph;
    base: ConfigPath;
    condition?: Condition | null;
  }>(),
  { condition: null },
);

const emit = defineEmits<{ apply: [op: GraphOp] }>();

const { t } = useI18n();
const scope = useVariableScope();

const variables = computed(() => scope(props.graph, props.nodeId));
const items = computed<readonly ConditionItem[]>(() => props.condition?.items ?? []);
const logic = computed(() => props.condition?.logic ?? 'and');
const pointer = computed(() => configPointer(props.base));
const full = computed(() => items.value.length >= CONDITION_ITEMS_MAX);
const removable = computed(() => items.value.length > CONDITION_ITEMS_MIN);

/** 左边的类型：按当前节点能引用的变量查，查不到（或类型推不出来）时为 null */
function typeOf(left: VariableRef | null | undefined): VarType | null {
  if (!left) {
    return null;
  }
  const [namespace, name] = left.ref;
  const found = variables.value.find((item) => item.namespace === namespace && item.name === name);
  return found?.type ?? null;
}

function apply(path: ConfigPath, value: unknown): void {
  emit('apply', configOp(props.nodeId, [...props.base, ...path], value));
}

function add(): void {
  apply(['items'], [...items.value, newConditionItem()]);
}

function remove(index: number): void {
  apply(
    ['items'],
    items.value.filter((_, at) => at !== index),
  );
}

/** 换左边；清除左边时这一行从头来 */
function setLeft(index: number, left: VariableRef | null): void {
  const item = items.value[index];
  if (!item || sameRef(item.left, left)) {
    return;
  }
  const next = left ? withLeft(item, left, typeOf(item.left), typeOf(left)) : newConditionItem();
  apply(['items', index], next);
}

function setOp(index: number, op: CompareOp): void {
  const item = items.value[index];
  if (item && item.op !== op) {
    apply(['items', index], withOp(item, op, typeOf(item.left)));
  }
}

function setRight(index: number, value: ValueOrRef | null): void {
  apply(['items', index, 'right'], value);
}
</script>

<template>
  <div class="condition-editor" :class="{ 'is-multi': items.length > 1 }">
    <div class="condition-editor__group">
      <div v-if="items.length > 1" class="condition-editor__logic">
        <ElButton
          class="condition-editor__toggle"
          size="small"
          round
          @click="apply(['logic'], toggledLogic(logic))"
        >
          {{ t(`agentLogic.logic.${logic}`) }}
        </ElButton>
      </div>
      <div class="condition-editor__rows">
        <ConditionRow
          v-for="(item, index) in items"
          :key="index"
          :graph="graph"
          :node-id="nodeId"
          :pointer="`${pointer}/items/${index}`"
          :item="item"
          :left-type="typeOf(item.left)"
          :removable="removable"
          @left="setLeft(index, $event)"
          @op="setOp(index, $event)"
          @right="setRight(index, $event)"
          @remove="remove(index)"
        />
      </div>
    </div>
    <IssueFormItem class="condition-editor__add" :node-id="nodeId" :path="`${pointer}/items`">
      <ElButton :icon="Plus" text :disabled="full || undefined" @click="add">
        {{ t('agentLogic.condition.add') }}
      </ElButton>
    </IssueFormItem>
  </div>
</template>

<style scoped lang="scss">
.condition-editor {
  width: 100%;

  &__group {
    display: flex;
    gap: 8px;
  }

  // 多行时左侧一道竖线把各行括起来，「且 / 或」在中间
  &__logic {
    position: relative;
    display: flex;
    flex-shrink: 0;
    align-items: center;
    justify-content: center;
    width: 44px;
    padding-bottom: 18px;

    &::before {
      position: absolute;
      inset: 16px 8px 34px 50%;
      content: '';
      border: 1px solid var(--el-border-color);
      border-right: none;
      border-radius: 6px 0 0 6px;
    }
  }

  &__toggle {
    position: relative;
    min-width: 36px;
    padding: 0 8px;
  }

  &__rows {
    flex: 1;
    min-width: 0;
  }

  &__add {
    margin-bottom: 0;
  }
}
</style>
