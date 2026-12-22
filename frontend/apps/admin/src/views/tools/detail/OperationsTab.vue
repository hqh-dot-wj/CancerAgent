<script setup lang="ts">
import { useCan } from '@agent-platform/auth';
import { EMPTY_VALUE } from '@agent-platform/shared';
import { ElSwitch, ElTableColumn } from 'element-plus';
import { computed, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import type { ToolOut } from '@/api/tools';
import HubTable from '@/views/models/shared/HubTable.vue';
import OperationHints from '../OperationHints.vue';
import OperationDrawer from './OperationDrawer.vue';
import OperationStateTag from './OperationStateTag.vue';
import { type OperationRow, useOperations } from './useOperations';

/**
 * 操作页签（toolhub-v1.md 12.4）：名称、标题、状态、「有副作用」「启用」开关；点一行打开抽屉看完整定义，
 * 待复核的在抽屉里对比、通过。没有 tool.manage 时只列可调用的操作，开关只读、没有「启用」列。
 * 已移除的操作开关不能动。复核通过后 emit changed（页头的待复核数要变）。
 */
defineOptions({ name: 'OperationsTab' });

const props = defineProps<{
  tool: ToolOut;
}>();

const emit = defineEmits<{
  changed: [];
}>();

const { t } = useI18n();
const { has } = useCan();
const manageable = computed(() => has('tool.manage'));
const operations = useOperations(() => props.tool.id, manageable);
const opened = ref<OperationRow>();

function locked(row: OperationRow): boolean {
  return (
    !manageable.value || row.review_status === 'removed' || operations.saving.has(row.operation)
  );
}

function onApproved(row: OperationRow): void {
  operations.replace(row);
  opened.value = row;
  emit('changed');
}
</script>

<template>
  <div class="operations-tab">
    <HubTable
      :rows="operations.rows.value"
      :loading="operations.load.loading"
      :failed="operations.load.failed"
      :empty-text="t('tools.operations.empty')"
      row-key="operation"
      row-class-name="operations-tab__row"
      @retry="operations.reload"
      @row-click="opened = $event"
    >
      <!-- @vue-generic {OperationRow} -->
      <ElTableColumn :label="t('tools.operations.columns.name')" min-width="200">
        <template #default="{ row }">
          <span class="operations-tab__name">
            <code class="operations-tab__code">{{ row.operation }}</code>
            <OperationHints :warnings="row.warnings ?? []" warnings-only />
          </span>
        </template>
      </ElTableColumn>
      <!-- @vue-generic {OperationRow} -->
      <ElTableColumn :label="t('tools.operations.columns.title')" min-width="160">
        <template #default="{ row }">{{ row.title || EMPTY_VALUE }}</template>
      </ElTableColumn>
      <!-- @vue-generic {OperationRow} -->
      <ElTableColumn :label="t('tools.operations.columns.status')" width="100">
        <template #default="{ row }">
          <OperationStateTag :review-status="row.review_status" :enabled="row.enabled" />
        </template>
      </ElTableColumn>
      <!-- @vue-generic {OperationRow} -->
      <ElTableColumn :label="t('tools.operations.columns.sideEffect')" width="100">
        <template #default="{ row }">
          <span v-if="row.operation" class="operations-tab__switch" @click.stop>
            <ElSwitch
              class="operations-tab__side-effect"
              :model-value="row.side_effect"
              :disabled="locked(row)"
              :aria-label="t('tools.operations.columns.sideEffect')"
              @update:model-value="operations.setSideEffect(row, Boolean($event))"
            />
          </span>
        </template>
      </ElTableColumn>
      <!-- @vue-generic {OperationRow} -->
      <ElTableColumn v-if="manageable" :label="t('tools.operations.columns.enabled')" width="90">
        <template #default="{ row }">
          <span v-if="row.operation" class="operations-tab__switch" @click.stop>
            <ElSwitch
              class="operations-tab__enabled"
              :model-value="row.enabled"
              :disabled="locked(row)"
              :aria-label="t('tools.operations.columns.enabled')"
              @update:model-value="operations.setEnabled(row, Boolean($event))"
            />
          </span>
        </template>
      </ElTableColumn>
    </HubTable>
    <OperationDrawer
      :tool-id="tool.id"
      :row="opened"
      :manageable="manageable"
      @close="opened = undefined"
      @approved="onApproved"
    />
  </div>
</template>

<style scoped lang="scss">
.operations-tab {
  :deep(.operations-tab__row) {
    cursor: pointer;
  }

  &__name {
    display: inline-flex;
    flex-wrap: wrap;
    gap: 6px;
    align-items: center;
  }

  &__code {
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    font-size: 12px;
  }

  &__switch {
    display: inline-flex;
  }
}
</style>
