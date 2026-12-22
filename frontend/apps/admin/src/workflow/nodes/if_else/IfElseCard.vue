<script setup lang="ts">
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import OutletRow from '../../canvas/OutletRow.vue';
import { useCardGraph } from '../../controls/cardGraph';
import { conditionSummary, useSummaryText } from '../../controls/conditionSummary';
import { outletLabelKey } from '../../controls/labels';
import { HANDLE_ELSE, handlesOf } from '../../dsl/nodeIo';
import type { AgentKind, NodeOf } from '../../dsl/types';

/**
 * 条件分支的画布卡片正文（admin-agent-v1.md 第 4.4、15 节）：按出口的顺序一个分支一行，最后一行「否则」，
 * 每行是一个 OutletRow（出口和「+」在行的右侧）。行首写「如果」「否则如果」，后面是条件的摘要，
 * 没配完的比较不写；变量写成「节点名 / 变量名」，节点名按 useCardGraph 的图取。
 */
defineOptions({ name: 'IfElseCard' });

const props = defineProps<{
  node: NodeOf<'if_else'>;
  kind: AgentKind;
}>();

interface Row {
  id: string;
  lead: string;
  summary: string;
}

const { t } = useI18n();
const graph = useCardGraph();
const text = useSummaryText(graph);

const rows = computed<Row[]>(() => {
  const config = props.node.config ?? {};
  const cases = config.cases ?? [];
  // 出口是各分支的 id 加最后的 else：下标对得上分支的是分支，最后一个是「否则」
  return handlesOf('if_else', config).map((id, index) => {
    const branch = cases[index];
    if (!branch) {
      return { id, lead: t(outletLabelKey(HANDLE_ELSE)), summary: '' };
    }
    const lead = t(index === 0 ? 'agentLogic.ifElse.if' : 'agentLogic.ifElse.elseIf');
    return { id, lead, summary: conditionSummary(branch.condition, text) };
  });
});
</script>

<template>
  <div class="if-else-card">
    <OutletRow v-for="(row, index) in rows" :key="`${index}:${row.id}`" :outlet-id="row.id">
      <span class="if-else-card__row">
        <span class="if-else-card__lead">{{ row.lead }}</span>
        <span v-if="row.summary" class="if-else-card__summary" :title="row.summary">
          {{ row.summary }}
        </span>
      </span>
    </OutletRow>
  </div>
</template>

<style scoped lang="scss">
.if-else-card {
  display: flex;
  flex-direction: column;
  font-size: 12px;
  line-height: 20px;

  &__row {
    display: flex;
    gap: 6px;
    min-width: 0;
    max-width: 100%;
  }

  &__lead {
    flex-shrink: 0;
    font-weight: 500;
    color: var(--ap-text-primary);
  }

  &__summary {
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    color: var(--ap-text-secondary);
    white-space: nowrap;
  }
}
</style>
