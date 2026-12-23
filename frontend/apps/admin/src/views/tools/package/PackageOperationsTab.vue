<script setup lang="ts">
import { useCan } from '@agent-platform/auth';
import { ElAlert, ElButton, ElTableColumn } from 'element-plus';
import { computed, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import type { ToolOut } from '@/api/tools';
import StatusTag from '@/components/common/StatusTag.vue';
import HubTable from '@/views/models/shared/HubTable.vue';
import OperationDrawer from '../detail/OperationDrawer.vue';
import { type OperationRow, useOperations } from '../detail/useOperations';
import { toolProblemText } from '../problems';
import { useToolPackage } from './useToolPackage';

/**
 * 从仓库装的工具的「操作」（store-v1.md 12.2），只读：名字、说明、有没有副作用，技能的是脚本。
 * 操作随版本走，不能在后台改、不用复核。名字取自包的权限摘要，说明和参数取自操作列表：没有 tool.manage 的人
 * 在工具停用时拿不到后者（接口给空列表），照样列出名字；取失败时名字也照样列出，表格上面写原因、能重试。
 * 换了版本、启停以后两样都重新取。函数包的名字点开看参数和返回的结构。
 */
defineOptions({ name: 'PackageOperationsTab' });

const props = defineProps<{
  tool: ToolOut;
}>();

interface ActionRow {
  readonly name: string;
  readonly sideEffect: boolean;
  /** 完整的定义；拿不到时为 null */
  readonly definition: OperationRow | null;
}

const { t } = useI18n();
const { has } = useCan();
const manageable = computed(() => has('tool.manage'));
const pkg = useToolPackage(() => props.tool);
const operations = useOperations(() => props.tool.id, manageable);
const opened = ref<OperationRow>();

const rows = computed<ActionRow[]>(() =>
  (pkg.detail.value?.permissions.actions ?? []).map((action) => ({
    name: action.name,
    sideEffect: action.side_effect,
    definition: operations.rows.value.find((row) => row.operation === action.name) ?? null,
  })),
);
/** 技能脚本的参数都一样，不用点开看 */
const expandable = computed(() => props.tool.type !== 'skill');
/** 说明没取到；连名字都没有时，表格里已经写了「加载失败」 */
const undescribed = computed(() => operations.load.failed && rows.value.length > 0);

function reload(): void {
  void pkg.reload();
  void operations.reload();
}

// 包由 useToolPackage 跟着工具重新取
watch(
  () => props.tool,
  () => void operations.reload(),
);
</script>

<template>
  <div class="package-operations">
    <ElAlert
      v-if="undescribed"
      class="package-operations__problem"
      type="error"
      :title="toolProblemText(operations.load.error)"
      :closable="false"
      show-icon
    >
      <ElButton link type="primary" @click="operations.reload">{{ t('common.retry') }}</ElButton>
    </ElAlert>
    <HubTable
      :rows="rows"
      :loading="pkg.load.loading || operations.load.loading"
      :failed="pkg.load.failed"
      :empty-text="t('tools.operations.empty')"
      row-key="name"
      @retry="reload"
    >
      <!-- @vue-generic {ActionRow} -->
      <ElTableColumn :label="t('tools.operations.columns.name')" min-width="200">
        <template #default="{ row }">
          <ElButton
            v-if="expandable && row.definition"
            class="package-operations__name"
            link
            type="primary"
            @click="opened = row.definition ?? undefined"
          >
            {{ row.name }}
          </ElButton>
          <code v-else class="package-operations__name">{{ row.name }}</code>
        </template>
      </ElTableColumn>
      <!-- @vue-generic {ActionRow} -->
      <ElTableColumn :label="t('toolPackage.operations.description')" min-width="320">
        <template #default="{ row }">{{ row.definition?.description }}</template>
      </ElTableColumn>
      <!-- @vue-generic {ActionRow} -->
      <ElTableColumn :label="t('tools.operations.columns.sideEffect')" width="120">
        <template #default="{ row }">
          <StatusTag
            v-if="row.name"
            :tone="row.sideEffect ? 'warning' : 'info'"
            :label="t(`toolPackage.permissions.${row.sideEffect ? 'sideEffect' : 'noSideEffect'}`)"
          />
        </template>
      </ElTableColumn>
    </HubTable>
    <OperationDrawer
      :tool-id="tool.id"
      :row="opened"
      :manageable="false"
      @close="opened = undefined"
    />
  </div>
</template>

<style scoped lang="scss">
.package-operations {
  &__problem {
    margin-bottom: 12px;
  }

  &__name {
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    font-size: 13px;
  }
}
</style>
