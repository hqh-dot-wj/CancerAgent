<script setup lang="ts">
import { useCan } from '@agent-platform/auth';
import { ElButton, ElInput } from 'element-plus';
import { computed, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { useRouter } from 'vue-router';
import { type KnowledgeBaseOut, listKnowledgeBases } from '@/api/knowledge';
import FilterBar from '@/components/common/FilterBar.vue';
import PageHeader from '@/components/common/PageHeader.vue';
import { provideModelCatalog } from '@/components/model/useModelCatalog';
import { useCursorList } from '@/composables/useCursorList';
import { useDebounced } from '@/composables/useDebounced';
import { ROUTE_NAMES } from '@/router/routes';
import KbCreateDialog from './bases/KbCreateDialog.vue';
import { KB_SEARCH_MAX_LENGTH } from './bases/kbForm';
import KbTable from './bases/KbTable.vue';

/**
 * 知识库列表（/knowledge，登录即可进；后端按授权过滤）：按名称搜索 + 游标表格。
 * 新建要 knowledge.create 和 model.read（要选向量空间），建好后跳到详情页。
 */
defineOptions({ name: 'KnowledgeListView' });

const { t } = useI18n();
const { has } = useCan();
const router = useRouter();
provideModelCatalog();

const keyword = ref('');
const q = ref('');
const search = useDebounced((value: string) => {
  q.value = value.trim();
});
const list = useCursorList((cursor) => listKnowledgeBases({ q: q.value || undefined, cursor }));
const creatable = computed(() => has('knowledge.create') && has('model.read'));
const creating = ref(false);

watch(q, () => void list.reset());

function openCreated(kb: KnowledgeBaseOut): void {
  void router.push({ name: ROUTE_NAMES.knowledgeDetail, params: { kbId: kb.id } });
}
</script>

<template>
  <div class="knowledge-list">
    <PageHeader :title="t('menus.knowledge')">
      <template v-if="creatable" #actions>
        <ElButton type="primary" @click="creating = true">{{ t('kbBases.create') }}</ElButton>
      </template>
    </PageHeader>
    <FilterBar>
      <ElInput
        v-model="keyword"
        :placeholder="t('kbBases.search')"
        :aria-label="t('kbBases.search')"
        :maxlength="KB_SEARCH_MAX_LENGTH"
        clearable
        @input="search.schedule"
        @change="search.flush"
        @clear="search.flush('')"
      />
    </FilterBar>
    <KbTable :list="list" :creatable="creatable && q === ''" @create="creating = true" />
    <KbCreateDialog v-if="creatable" v-model="creating" @created="openCreated" />
  </div>
</template>
