<script setup lang="ts">
import { Delete } from '@element-plus/icons-vue';
import { ElButton, ElOption, ElSelect } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import IssueFormItem from '../../controls/IssueFormItem.vue';
import { varTypeLabelKey } from '../../controls/labels';
import VariableSelect from '../../controls/VariableSelect.vue';
import type { ScopeVariable } from '../../dsl/scope';
import type { Graph, Ref as VariableRef } from '../../dsl/types';
import { type LoopUpdate, type LoopVariable, variableType } from './loop';

/**
 * 每轮后更新的一行：更新哪个循环变量（下拉，只列有名字的）、删除；下一行是取值（VariableSelect，
 * 只列和循环变量同类型的、容器里的节点的输出或容器变量，候选由外面的 BodyScope 给）。
 * 各格是一个 IssueFormItem，问题按 <pointer>/variable、/value 对上。改动只 emit。
 */
defineOptions({ name: 'LoopUpdateRow' });

const props = defineProps<{
  graph: Graph;
  nodeId: string;
  /** 这一行的 JSON Pointer，如 /config/updates/2 */
  pointer: string;
  item: LoopUpdate;
  variables: readonly LoopVariable[];
  accept: (variable: ScopeVariable) => boolean;
}>();

const emit = defineEmits<{
  variable: [name: string];
  value: [value: VariableRef | null];
  remove: [];
}>();

const { t } = useI18n();

const named = computed(() => props.variables.filter((variable) => variable.name));
const type = computed(() => variableType(props.variables, props.item.variable ?? ''));
const types = computed(() => (type.value ? [type.value] : undefined));

function setVariable(name: string): void {
  if (name && name !== props.item.variable) {
    emit('variable', name);
  }
}
</script>

<template>
  <div class="loop-update-row">
    <IssueFormItem :node-id="nodeId" :path="`${pointer}/variable`">
      <ElSelect
        :model-value="item.variable || undefined"
        :placeholder="t('agentContainers.loop.update.variable')"
        :aria-label="t('agentContainers.loop.update.variable')"
        :no-data-text="t('agentContainers.loop.noVariables')"
        @update:model-value="setVariable"
      >
        <ElOption
          v-for="variable in named"
          :key="variable.name"
          :value="variable.name"
          :label="variable.name"
        >
          <span class="loop-update-row__option">
            <span>{{ variable.name }}</span>
            <span class="loop-update-row__type">{{ t(varTypeLabelKey(variable.type)) }}</span>
          </span>
        </ElOption>
      </ElSelect>
    </IssueFormItem>
    <ElButton
      class="loop-update-row__remove"
      :icon="Delete"
      text
      :aria-label="t('agentContainers.loop.removeUpdate')"
      :title="t('agentContainers.loop.removeUpdate')"
      @click="emit('remove')"
    />
    <IssueFormItem :node-id="nodeId" :path="`${pointer}/value`">
      <VariableSelect
        :model-value="item.value ?? null"
        :graph="graph"
        :node-id="nodeId"
        :types="types"
        :accept="accept"
        :placeholder="t('agentContainers.loop.update.value')"
        :aria-label="t('agentContainers.loop.update.value')"
        @update:model-value="emit('value', $event)"
      />
    </IssueFormItem>
  </div>
</template>

<style scoped lang="scss">
.loop-update-row {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 32px;
  gap: 0 8px;
  align-items: start;

  & + & {
    padding-top: 12px;
    border-top: 1px solid var(--ap-border-color);
  }

  &__remove {
    margin-top: 4px;
  }

  &__option {
    display: flex;
    gap: 12px;
    justify-content: space-between;
  }

  &__type {
    font-size: 12px;
    color: var(--ap-text-secondary);
  }

  :deep(.el-select) {
    width: 100%;
  }
}
</style>
