<script setup lang="ts">
import { ElCheckbox, ElCheckboxGroup } from 'element-plus';
import { useI18n } from 'vue-i18n';
import StatusTag from '@/components/common/StatusTag.vue';
import { ENABLED_OPERATIONS_MAX, type OperationRow, operationStatusKey } from './bindingForm';

/**
 * 绑定启用的操作（admin-agent-v1.md 第 4.4 节「工具绑定」）：勾选，最多 50 项。
 * 有外部副作用的后面接 warning 标签「有副作用」，并标「需确认」（一律要确认）；没有副作用的在打开
 * 「需要确认」时也标「需确认」。不可用的（待复核、已停用、已移除……）标出状态，只能取消勾选。
 */
defineOptions({ name: 'BindingOperations' });

defineProps<{
  rows: readonly OperationRow[];
  requireConfirmation: boolean;
}>();

const checked = defineModel<string[]>({ required: true });

const { t } = useI18n();
</script>

<template>
  <ElCheckboxGroup v-model="checked" class="binding-operations" :max="ENABLED_OPERATIONS_MAX">
    <div v-for="row in rows" :key="row.operation" class="binding-operations__row">
      <ElCheckbox
        :value="row.operation"
        :disabled="(row.unavailable !== null && !checked.includes(row.operation)) || undefined"
      >
        <span class="binding-operations__title">{{ row.title }}</span>
        <span v-if="row.title !== row.operation" class="binding-operations__name">
          {{ row.operation }}
        </span>
      </ElCheckbox>
      <span class="binding-operations__tags">
        <StatusTag
          v-if="row.sideEffect"
          tone="warning"
          :label="t('agentTools.dialog.sideEffect')"
        />
        <StatusTag
          v-if="row.sideEffect || requireConfirmation"
          tone="primary"
          :label="t('agentTools.dialog.needsConfirm')"
        />
        <StatusTag
          v-if="row.unavailable"
          tone="danger"
          :label="t(operationStatusKey(row.unavailable))"
        />
      </span>
    </div>
    <p v-if="rows.length === 0" class="binding-operations__empty">
      {{ t('agentTools.dialog.noOperations') }}
    </p>
  </ElCheckboxGroup>
</template>

<style scoped lang="scss">
.binding-operations {
  display: flex;
  flex-direction: column;
  width: 100%;
  max-height: 280px;
  overflow-y: auto;

  &__row {
    display: flex;
    gap: 8px;
    align-items: center;
    justify-content: space-between;
    min-height: 32px;
  }

  &__name {
    margin-left: 6px;
    font-size: 12px;
    color: var(--ap-text-secondary);
  }

  &__tags {
    display: flex;
    flex-shrink: 0;
    gap: 4px;
  }

  &__empty {
    margin: 0;
    font-size: 14px;
    color: var(--ap-text-secondary);
  }
}
</style>
