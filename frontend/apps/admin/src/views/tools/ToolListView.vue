<script setup lang="ts">
import { Can, useCan } from '@agent-platform/auth';
import { ElButton, ElInput, ElOption, ElSelect } from 'element-plus';
import { computed, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { useRouter } from 'vue-router';
import { listTools, type ToolOut, type ToolStatus } from '@/api/tools';
import FilterBar from '@/components/common/FilterBar.vue';
import PageHeader from '@/components/common/PageHeader.vue';
import { useCursorList } from '@/composables/useCursorList';
import { useDebounced } from '@/composables/useDebounced';
import { ROUTE_NAMES } from '@/router/routes';
import { TOOL_SEARCH_MAX_LENGTH } from './list/toolForm';
import ToolRegisterDialog from './list/ToolRegisterDialog.vue';
import ToolTable from './list/ToolTable.vue';
import { useToolActions } from './list/useToolActions';
import { TOOL_STATUSES } from './toolStatus';

/**
 * 工具列表（/tools/list，要 tool.read；toolhub-v1.md 12.2）：按名称、状态筛选，游标翻页。
 * 有 tool.manage 时页头有「注册」，行内有同步、停用或启用、删除；注册成功后跳到详情页。
 */
defineOptions({ name: 'ToolListView' });

const { t } = useI18n();
const { has } = useCan();
const router = useRouter();

const keyword = ref('');
const q = ref('');
const status = ref<ToolStatus | ''>('');
const search = useDebounced((value: string) => {
  q.value = value.trim();
});
const list = useCursorList((cursor) =>
  listTools({ q: q.value || undefined, status: status.value || undefined, cursor }),
);
const manageable = computed(() => has('tool.manage'));
const filtered = computed(() => q.value !== '' || status.value !== '');
const actions = useToolActions(() => list.reload());
const registering = ref(false);

watch([q, status], () => void list.reset());

function openRegistered(tool: ToolOut): void {
  void router.push({ name: ROUTE_NAMES.toolDetail, params: { toolId: tool.id } });
}
</script>

<template>
  <div class="tool-list">
    <PageHeader :title="t('menus.toolList')">
      <template #actions>
        <Can perm="tool.manage">
          <ElButton type="primary" @click="registering = true">{{ t('tools.register') }}</ElButton>
        </Can>
      </template>
    </PageHeader>
    <FilterBar>
      <ElInput
        v-model="keyword"
        :placeholder="t('tools.search')"
        :aria-label="t('tools.search')"
        :maxlength="TOOL_SEARCH_MAX_LENGTH"
        clearable
        @input="search.schedule"
        @change="search.flush"
        @clear="search.flush('')"
      />
      <ElSelect
        v-model="status"
        class="tool-list__status"
        :placeholder="t('tools.statusFilter')"
        :aria-label="t('tools.statusFilter')"
        clearable
      >
        <ElOption
          v-for="value in TOOL_STATUSES"
          :key="value"
          :value="value"
          :label="t(`tools.status.${value}`)"
        />
      </ElSelect>
    </FilterBar>
    <ToolTable
      :list="list"
      :manageable="manageable"
      :creatable="manageable && !filtered"
      :busy="actions.busy"
      @create="registering = true"
      @sync="actions.sync"
      @toggle="actions.toggle"
      @remove="actions.remove"
    />
    <ToolRegisterDialog v-if="manageable" v-model="registering" @registered="openRegistered" />
  </div>
</template>
