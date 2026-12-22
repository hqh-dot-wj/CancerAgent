<script setup lang="ts">
import { Plus } from '@element-plus/icons-vue';
import { ElButton, ElForm } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import { nameProblems } from '../../controls/fieldDecl';
import { configOp } from '../../controls/fieldPath';
import IssueFormItem from '../../controls/IssueFormItem.vue';
import { refKey } from '../../controls/variableOptions';
import { type ConfigPath, setIn } from '../../dsl/graph';
import { availableVariables } from '../../dsl/scope';
import type { Ref as VarRef, VarType } from '../../dsl/types';
import type { NodePanelEmits, NodePanelProps } from '../spec';
import AggregatorGroupItem from './AggregatorGroupItem.vue';
import { AGGREGATOR_GROUPS_MAX, type AggregatorGroup, groupsOf, newGroup } from './groups';

/**
 * 聚合节点的配置面板正文（admin-agent-v1.md 第 4.4 节）：1–10 组，每组名字、方式、变量（AggregatorGroupItem）。
 * 只剩一组时不能删；组名重名就地标出（每组一个同名输出）。增删组改整个 groups，其余只改那一格；
 * 草稿里缺了 groups 时（同后端的默认一组）第一次修改把整份 groups 写进去。
 * 修改一律 emit；disabled 时只读，不 emit。换了节点整个面板重建。
 */
defineOptions({ name: 'AggregatorPanel' });

const props = defineProps<NodePanelProps<'aggregator'>>();

const emit = defineEmits<NodePanelEmits>();

const { t } = useI18n();
const groups = computed(() => groupsOf(props.node));
const problems = computed(() => nameProblems(groups.value, []));
const full = computed(() => groups.value.length >= AGGREGATOR_GROUPS_MAX);
/** 候选变量的类型：第一个引用定下一组的类型 */
const types = computed(
  () =>
    new Map<string, VarType | null>(
      availableVariables(props.graph, props.node.id).map((item) => [
        refKey(item.namespace, item.name),
        item.type,
      ]),
    ),
);

function typeOf(ref: VarRef): VarType | null {
  const [namespace, name] = ref.ref;
  return types.value.get(refKey(namespace, name)) ?? null;
}

function apply(path: ConfigPath, value: unknown): void {
  if (props.disabled) {
    return;
  }
  const op = props.node.config?.groups
    ? configOp(props.node.id, ['groups', ...path], value)
    : configOp(props.node.id, ['groups'], setIn(groups.value, path, value));
  emit('apply', op);
}

function setGroups(next: readonly AggregatorGroup[]): void {
  apply([], next);
}

function add(): void {
  setGroups([...groups.value, newGroup(groups.value)]);
}

function remove(index: number): void {
  setGroups(groups.value.filter((_, at) => at !== index));
}

function nameError(index: number): string {
  return problems.value.has(index) ? t('agentNodes.fieldDecl.duplicate') : '';
}
</script>

<template>
  <ElForm
    :key="node.id"
    class="aggregator-panel"
    label-position="top"
    :disabled="disabled"
    @submit.prevent
  >
    <AggregatorGroupItem
      v-for="(group, index) in groups"
      :key="index"
      :graph="graph"
      :node-id="node.id"
      :index="index"
      :group="group"
      :type-of="typeOf"
      :name-error="nameError(index)"
      :removable="groups.length > 1"
      @apply="apply"
      @remove="remove(index)"
    />
    <IssueFormItem :node-id="node.id" path="/config/groups">
      <!-- 没满时交给 ElForm 的 disabled（显式的 false 会盖过它） -->
      <ElButton :icon="Plus" :disabled="full || undefined" @click="add">
        {{ t('agentNodes.aggregator.addGroup') }}
      </ElButton>
    </IssueFormItem>
  </ElForm>
</template>
