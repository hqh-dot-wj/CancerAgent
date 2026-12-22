<script setup lang="ts">
import { Plus } from '@element-plus/icons-vue';
import { ElButton } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import { configOp } from '../../controls/fieldPath';
import IssueFormItem from '../../controls/IssueFormItem.vue';
import type { ConfigPath, GraphOp } from '../../dsl/graph';
import type { Graph, NodeOf } from '../../dsl/types';
import {
  actionsOf,
  HUMAN_INPUT_ACTIONS_MAX,
  HUMAN_INPUT_ACTIONS_MIN,
  type HumanInputAction,
  newAction,
} from './humanInput';
import HumanInputActionRow from './HumanInputActionRow.vue';

/**
 * 人工输入的按钮（admin-agent-v1.md 第 4.4 节）：每行名称、样式，1–5 个；按钮的 id 就是出口名，
 * 自动取、不显示。到上限后「添加按钮」不可点，只剩一个时「删除」不可点；删掉的按钮连出的线在同一步删掉
 * （dsl/structure.ts）。改一格 emit 这一格（actions/<下标>/label），增删 emit 整个 actions。
 * 「至少一个」的问题（/config/actions）显示在「添加按钮」下，按钮 id 的问题显示在它的名称下（HumanInputActionRow）。
 * 只读跟着所在 ElForm 的 disabled。
 */
defineOptions({ name: 'HumanInputActions' });

const props = defineProps<{
  graph: Graph;
  node: NodeOf<'human_input'>;
}>();

const emit = defineEmits<{ apply: [op: GraphOp] }>();

const { t } = useI18n();
const actions = computed(() => actionsOf(props.node));
const full = computed(() => actions.value.length >= HUMAN_INPUT_ACTIONS_MAX);
const removable = computed(() => actions.value.length > HUMAN_INPUT_ACTIONS_MIN);

function apply(path: ConfigPath, value: unknown): void {
  emit('apply', configOp(props.node.id, ['actions', ...path], value));
}

function setActions(next: readonly HumanInputAction[]): void {
  apply([], next);
}

function add(): void {
  setActions([...actions.value, newAction(props.graph, props.node)]);
}

function remove(index: number): void {
  setActions(actions.value.filter((_, at) => at !== index));
}
</script>

<template>
  <div class="human-input-actions">
    <HumanInputActionRow
      v-for="(item, index) in actions"
      :key="index"
      :node-id="node.id"
      :index="index"
      :action="item"
      :removable="removable"
      @change="(key, value) => apply([index, key], value)"
      @remove="remove(index)"
    />
    <p v-if="actions.length === 0" class="human-input-actions__empty">
      {{ t('agentNodes.humanInput.noActions') }}
    </p>
    <IssueFormItem class="human-input-actions__add" :node-id="node.id" path="/config/actions">
      <ElButton :icon="Plus" :disabled="full || undefined" @click="add">
        {{ t('agentNodes.humanInput.addAction') }}
      </ElButton>
    </IssueFormItem>
  </div>
</template>

<style scoped lang="scss">
.human-input-actions {
  width: 100%;

  &__empty {
    margin: 0 0 8px;
    font-size: 14px;
    color: var(--ap-text-secondary);
  }

  &__add {
    margin-bottom: 0;
  }
}
</style>
