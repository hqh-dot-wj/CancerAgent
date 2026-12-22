<script setup lang="ts">
import { ElButton, ElPopover, useFormDisabled } from 'element-plus';
import { nextTick, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import type { ScopeVariable } from '../dsl/scope';
import type { Graph, Ref as VariableRef, VarType } from '../dsl/types';
import VariablePicker from './VariablePicker.vue';

/**
 * 取值输入（ValueOrRefInput）旁边的 {x} 小按钮：常量和变量之间切换。
 * - 填的是常量时，点开变量选择器（只列 types 里的类型，不给时不按类型过滤），选中后 emit pick；
 * - 选的是变量时（active）按钮高亮，点一下 emit constant，换回常量。
 * 只读（跟着所在 ElForm 的 disabled）时不显示。
 */
defineOptions({ name: 'ValueOrRefToggle' });

const props = withDefaults(
  defineProps<{
    graph: Graph;
    nodeId: string;
    types?: readonly VarType[];
    active?: boolean;
  }>(),
  { types: undefined, active: false },
);

const emit = defineEmits<{ pick: [ref: VariableRef]; constant: [] }>();

const PICKER_WIDTH = 280;

const { t } = useI18n();
const isDisabled = useFormDisabled();
const open = ref(false);
const picker = ref<InstanceType<typeof VariablePicker>>();

watch(open, async (value) => {
  if (value) {
    await nextTick();
    picker.value?.focus();
  }
});

watch([isDisabled, () => props.active], ([disabled, active]) => {
  if (disabled || active) {
    open.value = false;
  }
});

function pick(variable: ScopeVariable): void {
  open.value = false;
  emit('pick', { ref: [variable.namespace, variable.name] });
}
</script>

<template>
  <ElButton
    v-if="!isDisabled && active"
    class="value-or-ref-toggle is-active"
    size="small"
    text
    :aria-label="t('agentLogic.value.toConstant')"
    :title="t('agentLogic.value.toConstant')"
    @click="emit('constant')"
  >
    {x}
  </ElButton>
  <ElPopover
    v-else-if="!isDisabled"
    v-model:visible="open"
    trigger="click"
    placement="bottom-start"
    :width="PICKER_WIDTH"
    :persistent="false"
  >
    <template #reference>
      <ElButton
        class="value-or-ref-toggle"
        size="small"
        text
        :aria-label="t('agentLogic.value.toVariable')"
        :title="t('agentLogic.value.toVariable')"
      >
        {x}
      </ElButton>
    </template>
    <VariablePicker
      v-if="open"
      ref="picker"
      :graph="graph"
      :node-id="nodeId"
      :types="types"
      @pick="pick"
      @close="open = false"
    />
  </ElPopover>
</template>

<style scoped lang="scss">
.value-or-ref-toggle {
  flex-shrink: 0;
  font-family: monospace;

  &.is-active {
    color: var(--el-color-primary);
  }
}
</style>
