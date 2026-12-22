<script setup lang="ts">
import { Delete } from '@element-plus/icons-vue';
import { ElButton } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import { configOp } from '../../controls/fieldPath';
import IssueFormItem from '../../controls/IssueFormItem.vue';
import ValueOrRefInput from '../../controls/ValueOrRefInput.vue';
import { configPointer, type GraphOp } from '../../dsl/graph';
import type { Graph, ValueOrRef } from '../../dsl/types';
import type { ToolArgument } from './toolConfig';

/**
 * 工具节点的参数（admin-agent-v1.md 第 4.4 节）：每个参数一个 ValueOrRefInput，问题按
 * /config/arguments/<参数名>（RFC 6901 转义）对上；必填的标星。清空时删掉这个参数（不是写常量 null：
 * null 会原样传给工具），由发布校验报 TOOL_ARGUMENT_MISSING。结构里没有的旧参数只能删。
 */
defineOptions({ name: 'ToolArguments' });

const props = defineProps<{
  graph: Graph;
  nodeId: string;
  items: readonly ToolArgument[];
  values: Readonly<Record<string, ValueOrRef>>;
}>();

const emit = defineEmits<{ apply: [op: GraphOp] }>();

const { t } = useI18n();
const rows = computed(() =>
  props.items.map((item) => ({ ...item, pointer: configPointer(['arguments', item.name]) })),
);

function set(name: string, value: ValueOrRef | null): void {
  emit('apply', configOp(props.nodeId, ['arguments', name], value ?? undefined));
}
</script>

<template>
  <IssueFormItem
    v-for="item in rows"
    :key="item.name"
    :node-id="nodeId"
    :path="item.pointer"
    :label="item.label"
    :required="item.required || undefined"
  >
    <div class="tool-arguments__row">
      <ValueOrRefInput
        class="tool-arguments__value"
        :graph="graph"
        :node-id="nodeId"
        :type="item.type"
        :model-value="values[item.name] ?? null"
        :aria-label="item.label"
        @update:model-value="set(item.name, $event)"
      />
      <ElButton
        v-if="item.extra"
        :icon="Delete"
        text
        :aria-label="t('agentNodes.tool.remove')"
        :title="t('agentNodes.tool.remove')"
        @click="set(item.name, null)"
      />
    </div>
  </IssueFormItem>
</template>

<style scoped lang="scss">
.tool-arguments {
  &__row {
    display: flex;
    gap: 4px;
    align-items: center;
    width: 100%;
  }

  &__value {
    flex: 1;
    min-width: 0;
  }
}
</style>
