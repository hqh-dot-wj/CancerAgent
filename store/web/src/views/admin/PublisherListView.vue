<script setup lang="ts">
import { ElButton, ElInput, ElOption, ElSelect, ElTableColumn } from 'element-plus';
import { ref, shallowRef, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { RouterLink } from 'vue-router';
import { listPublishers } from '@/api/publishers';
import type { ActiveStatus, InvitationCreated, Publisher } from '@/api/types';
import CursorTable from '@/components/common/CursorTable.vue';
import FilterBar from '@/components/common/FilterBar.vue';
import OnceLinkDialog from '@/components/common/OnceLinkDialog.vue';
import PageHeader from '@/components/common/PageHeader.vue';
import StatusTag from '@/components/common/StatusTag.vue';
import PublisherDialog from '@/components/publisher/PublisherDialog.vue';
import StatusAction from '@/components/publisher/StatusAction.vue';
import { useCursorList } from '@/composables/useCursorList';
import { useDebounced } from '@/composables/useDebounced';
import { ROUTE_NAMES } from '@/router/routes';
import { EMPTY_VALUE, formatTime } from '@/utils/format';
import { SEARCH_MAX_LENGTH } from '@/utils/limits';

/** 发布者列表，仓库管理员用；新建以后显示一次负责人的邀请链接 */
defineOptions({ name: 'PublisherListView' });

const STATUSES: readonly ActiveStatus[] = ['active', 'disabled'];

const { t } = useI18n();
const keyword = ref('');
const q = ref('');
const status = ref<ActiveStatus>();
const search = useDebounced((value: string) => (q.value = value.trim()));
const list = useCursorList<Publisher>((cursor) =>
  listPublishers({ q: q.value, status: status.value, cursor }),
);

const creating = ref(false);
const created = shallowRef<InvitationCreated>();
const linkOpen = ref(false);

watch([q, status], () => void list.reset());

function onCreated(invitation: InvitationCreated): void {
  created.value = invitation;
  linkOpen.value = true;
  void list.reset();
}
</script>

<template>
  <div>
    <PageHeader :title="t('menus.publishers')">
      <template #actions>
        <ElButton type="primary" @click="creating = true">{{ t('publishers.create') }}</ElButton>
      </template>
    </PageHeader>
    <FilterBar>
      <ElInput
        v-model="keyword"
        name="q"
        :placeholder="t('publishers.search')"
        :aria-label="t('publishers.search')"
        :maxlength="SEARCH_MAX_LENGTH"
        clearable
        @input="search.schedule"
        @change="search.flush"
        @clear="search.flush('')"
      />
      <ElSelect
        v-model="status"
        :placeholder="t('publishers.columns.status')"
        :aria-label="t('publishers.columns.status')"
        clearable
      >
        <ElOption
          v-for="value in STATUSES"
          :key="value"
          :value="value"
          :label="t(`publishers.status.${value}`)"
        />
      </ElSelect>
    </FilterBar>
    <CursorTable :list="list" :empty-text="t('publishers.empty')" row-key="name">
      <!-- @vue-generic {Publisher} -->
      <ElTableColumn :label="t('publishers.columns.displayName')" min-width="200">
        <template #default="{ row }">
          <template v-if="row.name">
            <RouterLink
              class="text-link"
              :to="{ name: ROUTE_NAMES.publisher, params: { publisher: row.name } }"
            >
              {{ row.display_name }}
            </RouterLink>
            <div class="publisher-list__name mono">{{ row.name }}</div>
          </template>
        </template>
      </ElTableColumn>
      <!-- @vue-generic {Publisher} -->
      <ElTableColumn :label="t('publishers.columns.status')" width="150">
        <template #default="{ row }">
          <span v-if="row.status" class="publisher-list__status">
            <StatusTag
              :tone="row.status === 'active' ? 'success' : 'info'"
              :label="t(`publishers.status.${row.status}`)"
            />
            <StatusTag v-if="row.is_new" tone="primary" :label="t('publishers.isNew')" />
          </span>
        </template>
      </ElTableColumn>
      <!-- @vue-generic {Publisher} -->
      <ElTableColumn :label="t('publishers.columns.namespaces')" min-width="200">
        <template #default="{ row }">
          <template v-if="row.namespaces?.length">
            <div v-for="name in row.namespaces" :key="name" class="mono">{{ name }}</div>
          </template>
          <span v-else>{{ EMPTY_VALUE }}</span>
        </template>
      </ElTableColumn>
      <!-- @vue-generic {Publisher} -->
      <ElTableColumn prop="member_count" :label="t('publishers.columns.members')" width="80" />
      <!-- @vue-generic {Publisher} -->
      <ElTableColumn prop="package_count" :label="t('publishers.columns.packages')" width="80" />
      <!-- @vue-generic {Publisher} -->
      <ElTableColumn :label="t('common.createdAt')" width="150">
        <template #default="{ row }">{{ formatTime(row.created_at) }}</template>
      </ElTableColumn>
      <!-- @vue-generic {Publisher} -->
      <ElTableColumn :label="t('common.actions')" width="90">
        <template #default="{ row }">
          <StatusAction v-if="row.name" :publisher="row" link @changed="list.reload()" />
        </template>
      </ElTableColumn>
    </CursorTable>
    <PublisherDialog v-model="creating" @created="onCreated" />
    <OnceLinkDialog v-model="linkOpen" :invitation="created" />
  </div>
</template>

<style scoped lang="scss">
.publisher-list {
  &__name {
    color: var(--ap-text-secondary);
  }

  &__status {
    display: inline-flex;
    gap: 6px;
  }
}
</style>
