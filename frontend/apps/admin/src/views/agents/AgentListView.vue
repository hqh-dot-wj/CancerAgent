<script setup lang="ts">
import { useCan } from '@agent-platform/auth';
import { ElButton, ElInput, ElOption, ElSelect } from 'element-plus';
import { computed, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { useRouter } from 'vue-router';
import { type AgentKind, type AgentOut, listAgents } from '@/api/agents';
import FilterBar from '@/components/common/FilterBar.vue';
import PageHeader from '@/components/common/PageHeader.vue';
import { useCursorList } from '@/composables/useCursorList';
import { useDebounced } from '@/composables/useDebounced';
import { ROUTE_NAMES } from '@/router/routes';
import { AGENT_KINDS, AGENT_SEARCH_MAX_LENGTH, kindKey } from './list/agentForm';
import AgentCreateDialog from './list/AgentCreateDialog.vue';
import AgentTable from './list/AgentTable.vue';
import type { AgentTab } from './tabs';

/**
 * 智能体列表（/agents，登录即可进；后端按授权过滤）：按名称搜索、按类型筛选 + 游标表格。
 * 新建要 agent.create，建好后跳到详情页的编排页签（新建的草稿是简单形状，先看到表单）。
 */
defineOptions({ name: 'AgentListView' });

const BUILD_TAB: AgentTab = 'build';

const { t } = useI18n();
const { has } = useCan();
const router = useRouter();

const keyword = ref('');
const q = ref('');
const kind = ref<AgentKind>();
const search = useDebounced((value: string) => {
  q.value = value.trim();
});
// 下拉清空时可能给空串，一律当作不筛选
const list = useCursorList((cursor) =>
  listAgents({ q: q.value || undefined, kind: kind.value || undefined, cursor }),
);
const creatable = computed(() => has('agent.create'));
const filtered = computed(() => q.value !== '' || Boolean(kind.value));
const creating = ref(false);

watch([q, kind], () => void list.reset());

function openCreated(agent: AgentOut): void {
  void router.push({
    name: ROUTE_NAMES.agentDetail,
    params: { agentId: agent.id },
    query: { tab: BUILD_TAB },
  });
}
</script>

<template>
  <div class="agent-list">
    <PageHeader :title="t('menus.agents')">
      <template v-if="creatable" #actions>
        <ElButton type="primary" @click="creating = true">{{ t('agents.create') }}</ElButton>
      </template>
    </PageHeader>
    <FilterBar>
      <ElInput
        v-model="keyword"
        :placeholder="t('agents.search')"
        :aria-label="t('agents.search')"
        :maxlength="AGENT_SEARCH_MAX_LENGTH"
        clearable
        @input="search.schedule"
        @change="search.flush"
        @clear="search.flush('')"
      />
      <ElSelect
        v-model="kind"
        :placeholder="t('agents.fields.kind')"
        :aria-label="t('agents.fields.kind')"
        clearable
      >
        <ElOption
          v-for="value in AGENT_KINDS"
          :key="value"
          :value="value"
          :label="t(kindKey(value))"
        />
      </ElSelect>
    </FilterBar>
    <AgentTable :list="list" :creatable="creatable && !filtered" @create="creating = true" />
    <AgentCreateDialog v-if="creatable" v-model="creating" @created="openCreated" />
  </div>
</template>
