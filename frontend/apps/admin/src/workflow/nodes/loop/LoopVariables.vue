<script setup lang="ts">
import { Plus } from '@element-plus/icons-vue';
import { ElButton } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import { nameProblems } from '../../controls/fieldDecl';
import { configOp } from '../../controls/fieldPath';
import type { ConfigPath, GraphOp } from '../../dsl/graph';
import type { Graph, NodeOf, ValueOrRef, VarType } from '../../dsl/types';
import {
  LOOP_RESERVED_NAMES,
  LOOP_VARIABLES_MAX,
  newLoopVariable,
  retypeVariable,
  variablesOf,
} from './loop';
import LoopVariableRow from './LoopVariableRow.vue';

/**
 * 循环变量的列表，0–10 个：改名字、初值只 emit 这一格（variables/<下标>/name、/initial），
 * 换类型时整行换掉（初值清空），增删 emit 整个 variables。行按下标作 key，问题路径不变。
 */
defineOptions({ name: 'LoopVariables' });

const props = defineProps<{ graph: Graph; node: NodeOf<'loop'> }>();

const emit = defineEmits<{ apply: [op: GraphOp] }>();

const { t } = useI18n();
const items = computed(() => variablesOf(props.node));
const full = computed(() => items.value.length >= LOOP_VARIABLES_MAX);
const problems = computed(() => nameProblems(items.value, LOOP_RESERVED_NAMES));

function set(path: ConfigPath, value: unknown): void {
  emit('apply', configOp(props.node.id, ['variables', ...path], value));
}

function nameError(index: number): string {
  const problem = problems.value.get(index);
  return problem ? t(`agentNodes.fieldDecl.${problem}`) : '';
}

function add(): void {
  set([], [...items.value, newLoopVariable(items.value)]);
}

function remove(index: number): void {
  set(
    [],
    items.value.filter((_, at) => at !== index),
  );
}

function setType(index: number, type: VarType): void {
  const item = items.value[index];
  if (item) {
    set([index], retypeVariable(item, type));
  }
}

function setInitial(index: number, value: ValueOrRef | null): void {
  set([index, 'initial'], value);
}
</script>

<template>
  <div class="loop-variables">
    <LoopVariableRow
      v-for="(item, index) in items"
      :key="index"
      :graph="graph"
      :node-id="node.id"
      :pointer="`/config/variables/${index}`"
      :item="item"
      :name-error="nameError(index)"
      @name="set([index, 'name'], $event)"
      @type="setType(index, $event)"
      @initial="setInitial(index, $event)"
      @remove="remove(index)"
    />
    <p v-if="items.length === 0" class="loop-variables__empty">
      {{ t('agentContainers.loop.noVariables') }}
    </p>
    <ElButton :icon="Plus" :disabled="full || undefined" @click="add">
      {{ t('agentContainers.loop.addVariable') }}
    </ElButton>
  </div>
</template>

<style scoped lang="scss">
.loop-variables {
  width: 100%;

  &__empty {
    margin: 0 0 8px;
    font-size: 14px;
    color: var(--ap-text-secondary);
  }
}
</style>
