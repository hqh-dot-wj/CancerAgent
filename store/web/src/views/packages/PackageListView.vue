<script setup lang="ts">
import { ElButton, ElInput, ElOption, ElSelect, ElTableColumn } from 'element-plus';
import { computed, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { RouterLink, useRoute, useRouter } from 'vue-router';
import { listPackages } from '@/api/packages';
import type { PackageListItem, PackageType, VersionStatus } from '@/api/types';
import CursorTable from '@/components/common/CursorTable.vue';
import FilterBar from '@/components/common/FilterBar.vue';
import PageHeader from '@/components/common/PageHeader.vue';
import { isSettling, VERSION_STATUSES } from '@/components/package/versionStatus';
import VersionStatusTag from '@/components/package/VersionStatusTag.vue';
import { useCursorList } from '@/composables/useCursorList';
import { useDebounced } from '@/composables/useDebounced';
import { usePolling } from '@/composables/usePolling';
import { packageLocation, ROUTE_NAMES, versionLocation } from '@/router/routes';
import { useSessionStore } from '@/stores/session';
import { EMPTY_VALUE, formatTime } from '@/utils/format';
import { NAME_MAX_LENGTH, SEARCH_MAX_LENGTH } from '@/utils/limits';

/**
 * 包列表：发布者看到自己的，仓库人员看到全部发布者的，多一列发布者和按发布者筛选
 * （地址里的 ?publisher=，从发布者页面能带过来）。最新版本还在检查、签名时自动刷新。
 */
defineOptions({ name: 'PackageListView' });

const PACKAGE_TYPES: readonly PackageType[] = ['function', 'skill'];

const { t } = useI18n();
const route = useRoute();
const router = useRouter();
const session = useSessionStore();

const keyword = ref('');
const q = ref('');
const type = ref<PackageType>();
const status = ref<VersionStatus>();
const publisher = computed(() => String(route.query.publisher ?? ''));
const publisherDraft = ref(publisher.value);
const filtered = computed(() => Boolean(q.value || type.value || status.value || publisher.value));

const search = useDebounced((value: string) => (q.value = value.trim()));
const list = useCursorList<PackageListItem>((cursor) =>
  listPackages({
    q: q.value,
    publisher: publisher.value,
    type: type.value,
    status: status.value,
    cursor,
  }),
);
usePolling(
  () => list.refresh(),
  () => list.items.some((item) => item.latest !== null && isSettling(item.latest)),
);

watch([q, type, status, publisher], () => void list.reset());
watch(publisher, (name) => (publisherDraft.value = name));

function filterPublisher(name: string): void {
  void router.replace({ query: name.trim() ? { publisher: name.trim() } : {} });
}
</script>

<template>
  <div>
    <PageHeader :title="t('menus.packages')">
      <template v-if="session.canPublish" #actions>
        <ElButton type="primary" @click="router.push({ name: ROUTE_NAMES.upload })">
          {{ t('menus.upload') }}
        </ElButton>
      </template>
    </PageHeader>
    <FilterBar>
      <ElInput
        v-model="keyword"
        name="q"
        :placeholder="t('packages.search')"
        :aria-label="t('packages.search')"
        :maxlength="SEARCH_MAX_LENGTH"
        clearable
        @input="search.schedule"
        @change="search.flush"
        @clear="search.flush('')"
      />
      <ElInput
        v-if="session.isStaff"
        v-model="publisherDraft"
        name="publisher"
        :placeholder="t('packages.publisherName')"
        :aria-label="t('packages.publisherName')"
        :maxlength="NAME_MAX_LENGTH"
        clearable
        @change="filterPublisher"
        @clear="filterPublisher('')"
      />
      <ElSelect
        v-model="type"
        :placeholder="t('packages.columns.type')"
        :aria-label="t('packages.columns.type')"
        clearable
      >
        <ElOption
          v-for="value in PACKAGE_TYPES"
          :key="value"
          :value="value"
          :label="t(`packages.type.${value}`)"
        />
      </ElSelect>
      <ElSelect
        v-model="status"
        :placeholder="t('packages.columns.status')"
        :aria-label="t('packages.columns.status')"
        clearable
      >
        <ElOption
          v-for="value in VERSION_STATUSES"
          :key="value"
          :value="value"
          :label="t(`packages.status.${value}`)"
        />
      </ElSelect>
    </FilterBar>
    <CursorTable :list="list" :empty-text="t('packages.empty')" row-key="id">
      <!-- @vue-generic {PackageListItem} -->
      <ElTableColumn :label="t('packages.columns.name')" min-width="280">
        <template #default="{ row }">
          <template v-if="row.id">
            <RouterLink class="text-link" :to="packageLocation(row.id)">
              {{ row.display_name }}
            </RouterLink>
            <div class="package-list__id mono">{{ row.id }}</div>
          </template>
        </template>
      </ElTableColumn>
      <!-- @vue-generic {PackageListItem} -->
      <ElTableColumn :label="t('packages.columns.type')" width="100">
        <template #default="{ row }">
          <template v-if="row.type">{{ t(`packages.type.${row.type}`) }}</template>
        </template>
      </ElTableColumn>
      <!-- @vue-generic {PackageListItem} -->
      <ElTableColumn
        v-if="session.isStaff"
        :label="t('packages.columns.publisher')"
        min-width="140"
        show-overflow-tooltip
      >
        <template #default="{ row }">{{ row.publisher?.display_name }}</template>
      </ElTableColumn>
      <!-- @vue-generic {PackageListItem} -->
      <ElTableColumn :label="t('packages.columns.latest')" width="140" show-overflow-tooltip>
        <template #default="{ row }">
          <RouterLink
            v-if="row.latest"
            class="text-link mono"
            :to="versionLocation(row.id, row.latest.version)"
          >
            {{ row.latest.version }}
          </RouterLink>
          <span v-else>{{ EMPTY_VALUE }}</span>
        </template>
      </ElTableColumn>
      <!-- @vue-generic {PackageListItem} -->
      <ElTableColumn :label="t('packages.columns.status')" width="110">
        <template #default="{ row }">
          <VersionStatusTag v-if="row.latest" :version="row.latest" />
        </template>
      </ElTableColumn>
      <!-- @vue-generic {PackageListItem} -->
      <ElTableColumn :label="t('packages.columns.updatedAt')" width="150">
        <template #default="{ row }">{{ formatTime(row.updated_at) }}</template>
      </ElTableColumn>
      <template v-if="session.canPublish && !filtered" #empty>
        <ElButton type="primary" @click="router.push({ name: ROUTE_NAMES.upload })">
          {{ t('menus.upload') }}
        </ElButton>
      </template>
    </CursorTable>
  </div>
</template>

<style scoped lang="scss">
.package-list__id {
  color: var(--ap-text-secondary);
}
</style>
