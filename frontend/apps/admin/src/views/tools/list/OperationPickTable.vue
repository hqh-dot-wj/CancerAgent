<script setup lang="ts">
import { EMPTY_VALUE } from '@agent-platform/shared';
import { ElCheckbox, ElSwitch, ElTable, ElTableColumn } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import type { OperationChoiceIn, OperationPreviewOut } from '@/api/tools';
import EmptyState from '@/components/common/EmptyState.vue';
import { updateModel } from '@/views/models/shared/useFieldModels';
import OperationHints from '../OperationHints.vue';

/**
 * 注册第二步：连接测试列出的全部操作。每行「启用」勾选、「有副作用」开关（初始值按 annotations 给），
 * 开关旁是 annotations 的小标签，名称旁标「描述可疑」；描述默认折叠，展开行看全文。
 * choices 与 operations 按名字对应，顺序同 operations。
 */
defineOptions({ name: 'OperationPickTable' });

const props = defineProps<{
  operations: readonly OperationPreviewOut[];
}>();

const choices = defineModel<OperationChoiceIn[]>({ required: true });

const { t } = useI18n();
const rows = computed(() => [...props.operations]);
const enabledCount = computed(() => choices.value.filter((choice) => choice.enabled).length);
const allEnabled = computed(
  () => choices.value.length > 0 && enabledCount.value === choices.value.length,
);
const someEnabled = computed(() => enabledCount.value > 0 && !allEnabled.value);

function choiceOf(name: string | undefined): OperationChoiceIn | undefined {
  return choices.value.find((choice) => choice.name === name);
}

/** 同一轮里连着改几行时，基于上一次改完的值再改（新值要等父组件渲染后才回到 model） */
function update(name: string, change: Partial<OperationChoiceIn>): void {
  updateModel(choices, (current) =>
    current.map((choice) => (choice.name === name ? { ...choice, ...change } : choice)),
  );
}

function enableAll(enabled: boolean): void {
  updateModel(choices, (current) => current.map((choice) => ({ ...choice, enabled })));
}
</script>

<template>
  <ElTable class="operation-pick" :data="rows" row-key="name" max-height="420">
    <!-- @vue-generic {OperationPreviewOut} -->
    <ElTableColumn type="expand" width="32">
      <template #default="{ row }">
        <p class="operation-pick__description">{{ row.description || EMPTY_VALUE }}</p>
      </template>
    </ElTableColumn>
    <!-- @vue-generic {OperationPreviewOut} -->
    <ElTableColumn width="64">
      <template #header>
        <ElCheckbox
          :model-value="allEnabled"
          :indeterminate="someEnabled"
          :aria-label="t('tools.preview.enabled')"
          @update:model-value="enableAll(Boolean($event))"
        >
          {{ t('tools.preview.enabled') }}
        </ElCheckbox>
      </template>
      <template #default="{ row }">
        <ElCheckbox
          v-if="choiceOf(row.name)"
          class="operation-pick__enabled"
          :model-value="choiceOf(row.name)?.enabled"
          :aria-label="row.name"
          @update:model-value="update(row.name, { enabled: Boolean($event) })"
        />
      </template>
    </ElTableColumn>
    <!-- @vue-generic {OperationPreviewOut} -->
    <ElTableColumn :label="t('tools.preview.name')" min-width="180">
      <template #default="{ row }">
        <span class="operation-pick__name">
          <code class="operation-pick__code">{{ row.name }}</code>
          <OperationHints :warnings="row.warnings" warnings-only />
        </span>
      </template>
    </ElTableColumn>
    <!-- @vue-generic {OperationPreviewOut} -->
    <ElTableColumn :label="t('tools.preview.title')" min-width="140" show-overflow-tooltip>
      <template #default="{ row }">{{ row.title || EMPTY_VALUE }}</template>
    </ElTableColumn>
    <!-- @vue-generic {OperationPreviewOut} -->
    <ElTableColumn :label="t('tools.preview.sideEffect')" min-width="200">
      <template #default="{ row }">
        <span class="operation-pick__side-effect">
          <ElSwitch
            v-if="choiceOf(row.name)"
            class="operation-pick__switch"
            :model-value="choiceOf(row.name)?.side_effect"
            :aria-label="t('tools.preview.sideEffect')"
            @update:model-value="update(row.name, { side_effect: Boolean($event) })"
          />
          <OperationHints :annotations="row.annotations" />
        </span>
      </template>
    </ElTableColumn>
    <template #empty>
      <EmptyState :text="t('tools.preview.empty')" />
    </template>
  </ElTable>
</template>

<style scoped lang="scss">
.operation-pick {
  &__description {
    padding: 0 16px 0 48px;
    margin: 0;
    font-size: 13px;
    line-height: 1.6;
    color: var(--ap-text-secondary);
    white-space: pre-wrap;
  }

  &__name,
  &__side-effect {
    display: inline-flex;
    flex-wrap: wrap;
    gap: 6px;
    align-items: center;
  }

  &__code {
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    font-size: 12px;
  }
}
</style>
