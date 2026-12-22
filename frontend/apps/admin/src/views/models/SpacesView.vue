<script setup lang="ts">
import { Can, useCan } from '@agent-platform/auth';
import { EMPTY_VALUE } from '@agent-platform/shared';
import { Plus } from '@element-plus/icons-vue';
import { ElButton, ElDialog, ElTableColumn } from 'element-plus';
import { computed, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import { type EmbeddingSpaceOut, listSpaceReferences } from '@/api/modelHub';
import PageHeader from '@/components/common/PageHeader.vue';
import { provideModelCatalog } from '@/components/model';
import HubTable from './shared/HubTable.vue';
import ReferenceSection from './shared/ReferenceSection.vue';
import { useDialogTarget } from './shared/useDialogTarget';
import SpaceCreateDialog from './spaces/SpaceCreateDialog.vue';

/**
 * 向量空间页（要 model.read）：模型 + 维度 + 向量类型，创建后不能修改，这一轮也不能删除。
 * 列表与模型名都取自模型目录，新建后刷新目录，知识库里的空间下拉也跟着更新。
 * 有 model.manage 时行操作「引用」列出在用它的知识库与迁移。
 */
defineOptions({ name: 'EmbeddingSpacesView' });

const { t } = useI18n();
const { has } = useCan();
const catalog = provideModelCatalog();
const creating = ref(false);
const referencing = useDialogTarget<EmbeddingSpaceOut>();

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
      <!-- @vue-generic {EmbeddingSpaceOut} -->
      <ElTableColumn
        v-if="canManage"
        :label="t('models.spaces.columns.actions')"
        width="90"
        fixed="right"
      >
        <template #default="{ row }">
          <ElButton link type="primary" @click="referencing.show(row)">
            {{ t('models.actions.references') }}
          </ElButton>
        </template>
      </ElTableColumn>
      <template v-if="canManage" #empty>
        <ElButton type="primary" :icon="Plus" @click="creating = true">
          {{ t('models.spaces.create') }}
        </ElButton>
      </template>
    </HubTable>
    <template v-if="canManage">
      <SpaceCreateDialog v-model="creating" :models="catalog.models" @created="onCreated" />
      <ElDialog
        v-model="referencing.open"
        class="spaces-view__references"
        :title="t('models.spaces.referencesTitle', { name: referencing.target?.name ?? '' })"
        width="480px"
        append-to-body
      >
        <ReferenceSection
          v-if="referencing.target"
          :key="referencing.target.id"
          :loader="(signal) => listSpaceReferences(referencing.target?.id ?? 0, signal)"
        />
      </ElDialog>
    </template>
  </div>
</template>
