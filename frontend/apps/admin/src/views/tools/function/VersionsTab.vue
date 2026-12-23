<script setup lang="ts">
import { useCan } from '@agent-platform/auth';
import { EMPTY_VALUE, formatDateTime } from '@agent-platform/shared';
import { ElButton, ElMessage, ElTableColumn } from 'element-plus';
import { computed, ref, shallowRef, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import {
  activateFunctionVersion,
  type FunctionVersionItem,
  listFunctionVersions,
} from '@/api/toolFunctions';
import type { ToolOut } from '@/api/tools';
import ConfirmAction from '@/components/common/ConfirmAction.vue';
import CursorTable from '@/components/common/CursorTable.vue';
import StatusTag from '@/components/common/StatusTag.vue';
import { useCursorList } from '@/composables/useCursorList';
import { useUserNames } from '@/composables/useUserNames';
import { showToolProblem } from '../problems';
import VersionViewer from './VersionViewer.vue';

/**
 * 函数工具的「版本」页签（executor-v1.md 10.2、11.3；列表要 tool.read）：新的在前，列是版本号（当前版本标
 * 「当前」）、说明、发布人、发布时间。有 tool.manage 时每行可以「查看代码」，不是当前版本的还可以「设为当前」
 * （回滚，确认框写明所有绑定马上改用它；已吊销的工具没有）。设为当前后 emit changed；工具的当前版本变了
 * （发布、回滚）时重新拉本页。
 */
defineOptions({ name: 'FunctionVersionsTab' });

const props = defineProps<{
  tool: ToolOut;
}>();

const emit = defineEmits<{
  changed: [];
}>();

const { t } = useI18n();
const { has } = useCan();
const manageable = computed(() => has('tool.manage'));
const activatable = computed(() => manageable.value && props.tool.status !== 'revoked');
const list = useCursorList((cursor) => listFunctionVersions(props.tool.id, { cursor }));
const { nameOf } = useUserNames(() => list.items.map((item) => item.created_by));
const viewing = shallowRef<FunctionVersionItem | null>(null);
const viewerOpen = ref(false);

watch(
  () => props.tool.function?.current_version_id,
  () => void list.reload(),
);

function view(version: FunctionVersionItem): void {
  viewing.value = version;
  viewerOpen.value = true;
}

async function activate(version: FunctionVersionItem): Promise<void> {
  await activateFunctionVersion(props.tool.id, version.id);
  ElMessage.success(t('tools.toast.activated'));
  emit('changed');
}
</script>

<template>
  <div class="function-versions">
    <CursorTable :list="list" :empty-text="t('tools.function.versions.empty')" row-key="id">
      <!-- @vue-generic {FunctionVersionItem} -->
      <ElTableColumn :label="t('tools.function.versions.columns.number')" width="140">
        <template #default="{ row }">
          <span v-if="row.id" class="function-versions__number">
            {{ t('tools.function.version', { version: row.number }) }}
            <StatusTag
              v-if="row.current"
              tone="success"
              :label="t('tools.function.versions.current')"
            />
          </span>
        </template>
      </ElTableColumn>
      <!-- @vue-generic {FunctionVersionItem} -->
      <ElTableColumn
        :label="t('tools.function.versions.columns.note')"
        min-width="240"
        show-overflow-tooltip
      >
        <template #default="{ row }">{{ row.id ? row.note || EMPTY_VALUE : '' }}</template>
      </ElTableColumn>
      <!-- @vue-generic {FunctionVersionItem} -->
      <ElTableColumn :label="t('tools.function.versions.columns.createdBy')" width="160">
        <template #default="{ row }">{{ row.id ? nameOf(row.created_by) : '' }}</template>
      </ElTableColumn>
      <!-- @vue-generic {FunctionVersionItem} -->
      <ElTableColumn :label="t('tools.function.versions.columns.createdAt')" width="180">
        <template #default="{ row }">{{ row.id ? formatDateTime(row.created_at) : '' }}</template>
      </ElTableColumn>
      <!-- @vue-generic {FunctionVersionItem} -->
      <ElTableColumn
        v-if="manageable"
        :label="t('tools.function.versions.columns.actions')"
        min-width="180"
      >
        <template #default="{ row }">
          <div v-if="row.id" class="function-versions__actions">
            <ElButton link type="primary" @click="view(row)">
              {{ t('tools.function.versions.view') }}
            </ElButton>
            <ConfirmAction
              v-if="activatable && !row.current"
              :label="t('tools.function.versions.activate')"
              :title="t('tools.function.versions.activateTitle')"
              :message="t('tools.function.versions.activateConfirm', { version: row.number })"
              type="primary"
              link
              @confirm="activate(row)"
              @error="showToolProblem"
            />
          </div>
        </template>
      </ElTableColumn>
    </CursorTable>
    <VersionViewer v-if="manageable" v-model="viewerOpen" :tool-id="tool.id" :version="viewing" />
  </div>
</template>

<style scoped lang="scss">
.function-versions {
  &__number {
    display: inline-flex;
    gap: 6px;
    align-items: center;
  }

  &__actions {
    display: flex;
    flex-wrap: wrap;
    gap: 0 4px;
    align-items: center;
  }
}
</style>
