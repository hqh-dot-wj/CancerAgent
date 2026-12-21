<script setup lang="ts">
import { formatDateTime } from '@agent-platform/shared';
import { ElButton, ElTableColumn } from 'element-plus';
import { useI18n } from 'vue-i18n';
import { RouterLink, type RouteLocationRaw } from 'vue-router';
import type { KnowledgeBaseOut } from '@/api/knowledge';
import CursorTable from '@/components/common/CursorTable.vue';
import EmptyState from '@/components/common/EmptyState.vue';
import StatusTag from '@/components/common/StatusTag.vue';
import { useModelCatalog } from '@/components/model/useModelCatalog';
import type { CursorList } from '@/composables/useCursorList';
import { ROUTE_NAMES } from '@/router/routes';

/**
 * 知识库列表：名称链接到详情页，下面一行是描述；空间换模型中时加短标签，删除中时标状态。
 * 空态在 creatable 时附「新建知识库」。
 */
defineOptions({ name: 'KbTable' });

defineProps<{
  list: CursorList<KnowledgeBaseOut>;
  /** 空态里附「新建知识库」 */
  creatable?: boolean;
}>();

const emit = defineEmits<{
  create: [];
}>();

const { t } = useI18n();
const catalog = useModelCatalog();

function detailRoute(kbId: string): RouteLocationRaw {
  return { name: ROUTE_NAMES.knowledgeDetail, params: { kbId } };
}
</script>

<template>
  <div class="kb-table">
    <CursorTable :list="list" row-key="id">
      <!-- @vue-generic {KnowledgeBaseOut} -->
      <ElTableColumn :label="t('kbBases.fields.name')" min-width="260">
        <template #default="{ row }">
          <RouterLink v-if="row.id" class="kb-table__name" :to="detailRoute(row.id)">
            {{ row.name }}
          </RouterLink>
          <div v-if="row.description" class="kb-table__description" :title="row.description">
            {{ row.description }}
          </div>
        </template>
      </ElTableColumn>
      <ElTableColumn
        prop="document_count"
        :label="t('kbBases.fields.documents')"
        width="100"
        align="right"
      />
      <ElTableColumn
        prop="chunk_count"
        :label="t('kbBases.fields.chunks')"
        width="100"
        align="right"
      />
      <!-- @vue-generic {KnowledgeBaseOut} -->
      <ElTableColumn :label="t('kbBases.fields.space')" min-width="200">
        <template #default="{ row }">
          <span class="kb-table__space">
            {{ catalog.spaceLabel(row.space_id) }}
            <StatusTag v-if="row.pending_space_id" tone="primary" :label="t('kbBases.migrating')" />
          </span>
        </template>
      </ElTableColumn>
      <!-- @vue-generic {KnowledgeBaseOut} -->
      <ElTableColumn :label="t('kbBases.fields.status')" width="100">
        <template #default="{ row }">
          <StatusTag
            v-if="row.status === 'deleting'"
            tone="warning"
            :label="t('knowledge.baseStatus.deleting')"
          />
        </template>
      </ElTableColumn>
      <!-- @vue-generic {KnowledgeBaseOut} -->
      <ElTableColumn :label="t('kbBases.fields.updatedAt')" width="180">
        <template #default="{ row }">{{ formatDateTime(row.updated_at) }}</template>
      </ElTableColumn>
      <template #empty>
        <EmptyState v-if="list.error" :text="t('common.loadFailed')">
          <ElButton link type="primary" @click="list.reload()">{{ t('common.retry') }}</ElButton>
        </EmptyState>
        <EmptyState v-else-if="creatable" :text="t('kbBases.empty')">
          <ElButton type="primary" @click="emit('create')">{{ t('kbBases.create') }}</ElButton>
        </EmptyState>
        <EmptyState v-else :text="t('kbBases.empty')" />
      </template>
    </CursorTable>
  </div>
</template>

<style scoped lang="scss">
.kb-table {
  &__name {
    font-weight: 500;
    color: var(--el-color-primary);
    text-decoration: none;

    &:hover {
      text-decoration: underline;
    }
  }

  &__description {
    overflow: hidden;
    text-overflow: ellipsis;
    font-size: 12px;
    line-height: 1.5;
    color: var(--ap-text-secondary);
    white-space: nowrap;
  }

  &__space {
    display: inline-flex;
    gap: 6px;
    align-items: center;
  }
}
</style>
