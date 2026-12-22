<script setup lang="ts">
import { Delete, Plus } from '@element-plus/icons-vue';
import { ElButton, ElForm, ElInputNumber } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import ConditionEditor from '../../controls/ConditionEditor.vue';
import { newCondition } from '../../controls/conditionRules';
import { configOp } from '../../controls/fieldPath';
import IssueFormItem from '../../controls/IssueFormItem.vue';
import { BodyScope } from '../../controls/variableScope';
import type { GraphOp } from '../../dsl/graph';
import type { NodePanelEmits, NodePanelProps } from '../spec';
import { LOOP_ITERATIONS_DEFAULT, LOOP_ITERATIONS_MAX, LOOP_ITERATIONS_MIN } from './loop';
import LoopUpdates from './LoopUpdates.vue';
import LoopVariables from './LoopVariables.vue';

/**
 * 循环的配置面板（admin-agent-v1.md 第 4.4 节）：
 * - 最多几轮 1–100，清空时回到 10；
 * - 循环变量：名字、类型（不含文件类）、初值，初值的候选是循环节点自己能引用的；
 * - 结束条件：可以不设（跑到上限）；设了是一组 ConditionEditor，每轮更新完循环变量后判断；
 * - 每轮后更新：循环变量 ← 容器里的节点的输出或容器变量。
 * 结束条件和每轮后更新是每轮跑完时取值的，包在 BodyScope 里，候选按 bodyVariables 列。
 * 每个字段改一次 emit 一个 node.config 操作；disabled 时整张表单只读，也不 emit。
 */
defineOptions({ name: 'LoopPanel' });

const props = defineProps<NodePanelProps<'loop'>>();

const emit = defineEmits<NodePanelEmits>();

const BREAK_CONDITION = ['break_condition'] as const;

const { t } = useI18n();
const config = computed(() => props.node.config);

function apply(op: GraphOp): void {
  if (!props.disabled) {
    emit('apply', op);
  }
}

function set(key: string, value: unknown): void {
  apply(configOp(props.node.id, [key], value));
}

function setMaxIterations(value: number | null | undefined): void {
  set('max_iterations', value ?? LOOP_ITERATIONS_DEFAULT);
}
</script>

<template>
  <ElForm
    :key="node.id"
    class="loop-panel"
    label-position="top"
    :disabled="disabled"
    @submit.prevent
  >
    <IssueFormItem
      :node-id="node.id"
      path="/config/max_iterations"
      :label="t('agentContainers.loop.maxIterations')"
    >
      <ElInputNumber
        :model-value="config?.max_iterations ?? LOOP_ITERATIONS_DEFAULT"
        :min="LOOP_ITERATIONS_MIN"
        :max="LOOP_ITERATIONS_MAX"
        :step="1"
        step-strictly
        :value-on-clear="LOOP_ITERATIONS_DEFAULT"
        controls-position="right"
        :aria-label="t('agentContainers.loop.maxIterations')"
        @change="setMaxIterations"
      />
    </IssueFormItem>
    <IssueFormItem
      :node-id="node.id"
      path="/config/variables"
      :label="t('agentContainers.loop.variables')"
    >
      <LoopVariables :graph="graph" :node="node" @apply="apply" />
    </IssueFormItem>
    <BodyScope>
      <IssueFormItem
        :node-id="node.id"
        path="/config/break_condition"
        :label="t('agentContainers.loop.breakCondition')"
      >
        <div v-if="config?.break_condition" class="loop-panel__condition">
          <ConditionEditor
            :node-id="node.id"
            :graph="graph"
            :base="BREAK_CONDITION"
            :condition="config.break_condition"
            @apply="apply"
          />
          <ElButton
            class="loop-panel__remove"
            :icon="Delete"
            text
            :aria-label="t('agentContainers.loop.removeBreakCondition')"
            :title="t('agentContainers.loop.removeBreakCondition')"
            @click="set('break_condition', null)"
          />
        </div>
        <ElButton v-else :icon="Plus" @click="set('break_condition', newCondition())">
          {{ t('agentContainers.loop.addBreakCondition') }}
        </ElButton>
      </IssueFormItem>
      <IssueFormItem
        :node-id="node.id"
        path="/config/updates"
        :label="t('agentContainers.loop.updates')"
      >
        <LoopUpdates :graph="graph" :node="node" @apply="apply" />
      </IssueFormItem>
    </BodyScope>
  </ElForm>
</template>

<style scoped lang="scss">
.loop-panel {
  &__condition {
    display: flex;
    gap: 8px;
    align-items: flex-start;
    width: 100%;
  }

  &__remove {
    flex: none;
    margin-top: 4px;
  }
}
</style>
