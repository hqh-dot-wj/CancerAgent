<script setup lang="ts">
import { Plus } from '@element-plus/icons-vue';
import { ElButton } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import { configOp } from '../../controls/fieldPath';
import type { ConfigPath, GraphOp } from '../../dsl/graph';
import { bodyVariables } from '../../dsl/scope';
import type { Graph, NodeOf, Ref as VariableRef, VarType } from '../../dsl/types';
import {
  LOOP_UPDATES_MAX,
  newLoopUpdate,
  updateSources,
  updatesOf,
  variablesOf,
  variableType,
} from './loop';
import LoopUpdateRow from './LoopUpdateRow.vue';

/**
 * 每轮后更新的列表，0–10 项：改取值只 emit 这一格（updates/<下标>/value）；换循环变量时整行换掉，
 * 取值和新变量的类型对不上就清空；增删 emit 整个 updates。行按下标作 key，问题路径不变。
 * 要放在 BodyScope 里：取值是每轮跑完时取的。
 */
defineOptions({ name: 'LoopUpdates' });

const props = defineProps<{ graph: Graph; node: NodeOf<'loop'> }>();

const emit = defineEmits<{ apply: [op: GraphOp] }>();

const { t } = useI18n();
const items = computed(() => updatesOf(props.node));
const variables = computed(() => variablesOf(props.node));
const full = computed(() => items.value.length >= LOOP_UPDATES_MAX);
const accept = computed(() => updateSources(props.graph, props.node.id));

function set(path: ConfigPath, value: unknown): void {
  emit('apply', configOp(props.node.id, ['updates', ...path], value));
}

function typeOfRef(value: VariableRef | null | undefined): VarType | null {
  if (!value) {
    return null;
  }
  const [namespace, name] = value.ref;
  const found = bodyVariables(props.graph, props.node.id).find(
    (item) => item.namespace === namespace && item.name === name,
  );
  return found?.type ?? null;
}

function add(): void {
  set([], [...items.value, newLoopUpdate(variables.value, items.value)]);
}

function remove(index: number): void {
  set(
    [],
    items.value.filter((_, at) => at !== index),
  );
}

function setVariable(index: number, name: string): void {
  const item = items.value[index];
  if (!item) {
    return;
  }
  const kept = typeOfRef(item.value) === variableType(variables.value, name);
  set([index], { variable: name, value: kept ? (item.value ?? null) : null });
}

function setValue(index: number, value: VariableRef | null): void {
  set([index, 'value'], value);
}
</script>

<template>
  <div class="loop-updates">
    <LoopUpdateRow
      v-for="(item, index) in items"
      :key="index"
      :graph="graph"
      :node-id="node.id"
      :pointer="`/config/updates/${index}`"
      :item="item"
      :variables="variables"
      :accept="accept"
      @variable="setVariable(index, $event)"
      @value="setValue(index, $event)"
      @remove="remove(index)"
    />
    <p v-if="items.length === 0" class="loop-updates__empty">
      {{ t('agentContainers.loop.noUpdates') }}
    </p>
    <ElButton :icon="Plus" :disabled="full || undefined" @click="add">
      {{ t('agentContainers.loop.addUpdate') }}
    </ElButton>
  </div>
</template>

<style scoped lang="scss">
.loop-updates {
  width: 100%;

  &__empty {
    margin: 0 0 8px;
    font-size: 14px;
    color: var(--ap-text-secondary);
  }
}
</style>
