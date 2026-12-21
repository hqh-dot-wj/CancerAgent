<script setup lang="ts">
import { Can, useCan } from '@agent-platform/auth';
import { EMPTY_VALUE } from '@agent-platform/shared';
import { Plus } from '@element-plus/icons-vue';
import { ElButton, ElTableColumn } from 'element-plus';
import { computed, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import type { EmbeddingSpaceOut } from '@/api/modelHub';
import PageHeader from '@/components/common/PageHeader.vue';
import { provideModelCatalog } from '@/components/model';
import HubTable from './shared/HubTable.vue';
import SpaceCreateDialog from './spaces/SpaceCreateDialog.vue';

/**
 * 向量空间页（要 model.read）：模型 + 维度 + 向量类型，创建后不能修改。
 * 列表与模型名都取自模型目录，新建后刷新目录，知识库里的空间下拉也跟着更新。
 */
defineOptions({ name: 'EmbeddingSpacesView' });

const { t } = useI18n();
const { has } = useCan();
const catalog = provideModelCatalog();
const creating = ref(false);

const canManage = computed(() => has('model.manage'));

function modelLabel(modelId: EmbeddingSpaceOut['model_id'] | undefined): string {
  return catalog.targetLabel(modelId) || EMPTY_VALUE;
}

function onCreated(): void {
  void catalog.reload();
}
</script>

<template>
  <div class="spaces-view">
    <PageHeader :title="t('menus.embeddingSpaces')">
      <template #actions>
        <Can perm="model.manage">
          <ElButton type="primary" :icon="Plus" @click="creating = true">
            {{ t('models.spaces.create') }}
          </ElButton>
        </Can>
      </template>
    </PageHeader>
    <HubTable
      :rows="catalog.spaces"
      :loading="catalog.loading"
      :failed="catalog.failed"
      :empty-text="t('models.spaces.empty')"
      row-key="id"
      @retry="catalog.reload"
    >
      <ElTableColumn prop="id" :label="t('models.spaces.columns.id')" width="80" />
      <ElTableColumn prop="name" :label="t('models.spaces.columns.name')" min-width="160" />
      <!-- @vue-generic {EmbeddingSpaceOut} -->
      <ElTableColumn :label="t('models.spaces.columns.model')" min-width="180">
        <template #default="{ row }">{{ modelLabel(row.model_id) }}</template>
      </ElTableColumn>
      <ElTableColumn prop="dims" :label="t('models.spaces.columns.dims')" width="100" />
      <ElTableColumn prop="vector_type" :label="t('models.spaces.columns.type')" width="110" />
      <ElTableColumn prop="model_version" :label="t('models.spaces.columns.version')" width="120" />
      <template v-if="canManage" #empty>
        <ElButton type="primary" :icon="Plus" @click="creating = true">
          {{ t('models.spaces.create') }}
        </ElButton>
      </template>
    </HubTable>
    <SpaceCreateDialog
      v-if="canManage"
      v-model="creating"
      :models="catalog.models"
      @created="onCreated"
    />
  </div>
</template>
