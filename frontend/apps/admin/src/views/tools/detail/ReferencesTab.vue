<script setup lang="ts">
import { ElTableColumn } from 'element-plus';
import { shallowRef, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { RouterLink, type RouteLocationRaw } from 'vue-router';
import { listToolReferences, type ToolOut, type ToolReferenceOut } from '@/api/tools';
import StatusTag from '@/components/common/StatusTag.vue';
import { useLatestLoad } from '@/composables/useLatestLoad';
import { ROUTE_NAMES } from '@/router/routes';
import HubTable from '@/views/models/shared/HubTable.vue';

/**
 * 引用页签（toolhub-v1.md 12.4）：工具的每个绑定一行：智能体（链接到智能体页面）、绑定别名、
 * 当前线上版本是否在用（在用时写版本号）。
 */
defineOptions({ name: 'ToolReferencesTab' });

const props = defineProps<{
  tool: ToolOut;
}>();

const { t } = useI18n();
const rows = shallowRef<ToolReferenceOut[]>([]);
const load = useLatestLoad();

function reload(): Promise<void> {
  const id = props.tool.id;
  return load.run(
    (signal) => listToolReferences(id, signal),
    (next) => (rows.value = next),
  );
}

function agentRoute(agentId: string): RouteLocationRaw {
  return { name: ROUTE_NAMES.agentDetail, params: { agentId } };
}

function usage(row: ToolReferenceOut): string {
  if (!row.in_use) {
    return t('tools.references.unused');
  }
  return row.version === null
    ? t('tools.references.inUsePlain')
    : t('tools.references.inUse', { version: row.version });
}

watch(
  () => props.tool.id,
  () => void reload(),
  { immediate: true },
);
</script>

<template>
  <HubTable
    :rows="rows"
    :loading="load.loading"
    :failed="load.failed"
    :empty-text="t('tools.references.empty')"
    row-key="binding_id"
    @retry="reload"
  >
    <!-- @vue-generic {ToolReferenceOut} -->
    <ElTableColumn :label="t('tools.references.agent')" min-width="200">
      <template #default="{ row }">
        <RouterLink
          v-if="row.agent_id"
          class="references-tab__agent"
          :to="agentRoute(row.agent_id)"
        >
          {{ row.agent_name ?? row.agent_id }}
        </RouterLink>
      </template>
    </ElTableColumn>
    <!-- @vue-generic {ToolReferenceOut} -->
    <ElTableColumn :label="t('tools.references.alias')" min-width="160">
      <template #default="{ row }">
        <code class="references-tab__alias">{{ row.alias }}</code>
      </template>
    </ElTableColumn>
    <!-- @vue-generic {ToolReferenceOut} -->
    <ElTableColumn :label="t('tools.references.current')" width="140">
      <template #default="{ row }">
        <StatusTag
          v-if="row.agent_id"
          :tone="row.in_use ? 'success' : 'info'"
          :label="usage(row)"
        />
      </template>
    </ElTableColumn>
  </HubTable>
</template>

<style scoped lang="scss">
.references-tab {
  &__agent {
    color: var(--el-color-primary);
    text-decoration: none;

    &:hover {
      text-decoration: underline;
    }
  }

  &__alias {
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    font-size: 12px;
  }
}
</style>
