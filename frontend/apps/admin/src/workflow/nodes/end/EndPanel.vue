<script setup lang="ts">
import { Plus } from '@element-plus/icons-vue';
import { ElButton, ElForm } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import { END_OUTPUTS_MAX } from '../../controls/bounds';
import { nameProblems, uniqueFieldName } from '../../controls/fieldDecl';
import { configOp } from '../../controls/fieldPath';
import IssueFormItem from '../../controls/IssueFormItem.vue';
import { configPointer, type ConfigPath } from '../../dsl/graph';
import type { Ref as VarRef } from '../../dsl/types';
import type { NodePanelEmits, NodePanelProps } from '../spec';
import EndOutputRow from './EndOutputRow.vue';

/**
 * 结束节点的配置面板正文（admin-agent-v1.md 第 4.4 节）：输出，每行输出名 + 取值，1–20 行。
 * 重名就地标出（后端对后出现的报 NAME_DUPLICATE）；增删改整个列表，改名、改取值只改那一格。
 * 修改一律 emit；disabled 时只读，不 emit。换了节点整个面板重建。
 */
defineOptions({ name: 'EndPanel' });

const props = defineProps<NodePanelProps<'end'>>();

const emit = defineEmits<NodePanelEmits>();

const OUTPUTS: ConfigPath = ['outputs'];
const NAME_PREFIX = 'output';

const { t } = useI18n();
const outputs = computed(() => props.node.config?.outputs ?? []);
const problems = computed(() => nameProblems(outputs.value, []));
const full = computed(() => outputs.value.length >= END_OUTPUTS_MAX);

function apply(path: ConfigPath, value: unknown): void {
  if (!props.disabled) {
    emit('apply', configOp(props.node.id, [...OUTPUTS, ...path], value));
  }
}

function add(): void {
  apply([], [...outputs.value, { name: uniqueFieldName(NAME_PREFIX, outputs.value), value: null }]);
}

function remove(index: number): void {
  apply(
    [],
    outputs.value.filter((_, at) => at !== index),
  );
}

function nameError(index: number): string {
  return problems.value.has(index) ? t('agentNodes.fieldDecl.duplicate') : '';
}

function setValue(index: number, value: VarRef | null): void {
  apply([index, 'value'], value);
}
</script>

<template>
  <ElForm
    :key="node.id"
    class="end-panel"
    label-position="top"
    :disabled="disabled"
    @submit.prevent
  >
    <IssueFormItem :node-id="node.id" path="/config/outputs">
      <div class="end-panel__body">
        <div v-if="outputs.length > 0" class="end-panel__grid" role="table">
          <div class="end-panel__head" role="columnheader">{{ t('agentNodes.outputs.name') }}</div>
          <div class="end-panel__head" role="columnheader">{{ t('agentNodes.outputs.value') }}</div>
          <span class="end-panel__head" />
          <EndOutputRow
            v-for="(output, index) in outputs"
            :key="index"
            :graph="graph"
            :node-id="node.id"
            :pointer="configPointer([...OUTPUTS, index])"
            :output="output"
            :name-error="nameError(index)"
            :removable="outputs.length > 1"
            @name="apply([index, 'name'], $event)"
            @value="setValue(index, $event)"
            @remove="remove(index)"
          />
        </div>
        <p v-else class="end-panel__empty">{{ t('agentNodes.outputs.empty') }}</p>
        <!-- 没满时交给 ElForm 的 disabled（显式的 false 会盖过它） -->
        <ElButton :icon="Plus" :disabled="full || undefined" @click="add">
          {{ t('agentNodes.outputs.add') }}
        </ElButton>
      </div>
    </IssueFormItem>
  </ElForm>
</template>

<style scoped lang="scss">
.end-panel {
  &__body {
    width: 100%;
  }

  &__grid {
    display: grid;
    grid-template-columns: minmax(96px, 1fr) minmax(120px, 1.4fr) 32px;
    gap: 0 8px;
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
