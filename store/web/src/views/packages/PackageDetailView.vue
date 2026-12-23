<script setup lang="ts">
import { ElButton, ElTable, ElTableColumn, vLoading } from 'element-plus';
import { computed, ref, shallowRef, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { RouterLink, useRoute } from 'vue-router';
import { getPackage, revokePackage, revokeVersion } from '@/api/packages';
import { showProblem } from '@/api/problem';
import type { PackageDetail, RevokeInput, VersionBrief } from '@/api/types';
import LoadFailure from '@/components/common/LoadFailure.vue';
import PageHeader from '@/components/common/PageHeader.vue';
import RevokeDialog from '@/components/package/RevokeDialog.vue';
import RiskTag from '@/components/package/RiskTag.vue';
import { useVersionActions } from '@/components/package/useVersionActions';
import { isSettling, versionActions } from '@/components/package/versionStatus';
import VersionStatusTag from '@/components/package/VersionStatusTag.vue';
import { useLatestLoad } from '@/composables/useLatestLoad';
import { usePolling } from '@/composables/usePolling';
import { ROUTE_NAMES, versionLocation, versionRef } from '@/router/routes';
import { useSessionStore } from '@/stores/session';
import { formatBytes, formatTime } from '@/utils/format';

/** 包详情：版本表。发布者能撤回、恢复，仓库人员还能吊销一个版本或者整个包 */
defineOptions({ name: 'PackageDetailView' });

const { t } = useI18n();
const route = useRoute();
const session = useSessionStore();
const reference = { namespace: String(route.params.namespace), name: String(route.params.name) };
const packageId = `${reference.namespace}/${reference.name}`;

const detail = shallowRef<PackageDetail>();
const load = useLatestLoad();
const actions = useVersionActions(() => reload());
/** 正在吊销的版本号；空串是整个包 */
const revoking = ref('');
const revokeOpen = ref(false);
const versions = computed(() => detail.value?.versions ?? []);
/** 有一个版本能吊销，才谈得上吊销整个包 */
const packageRevocable = computed(() => versions.value.some((item) => allowed(item).revoke));

function allowed(version: VersionBrief) {
  return versionActions(version, session);
}

function reload(quiet = false): Promise<void> {
  return load.run(
    () => getPackage(reference),
    (next) => (detail.value = next),
    quiet,
  );
}

function openRevoke(version = ''): void {
  revoking.value = version;
  revokeOpen.value = true;
}

function submitRevoke(input: RevokeInput) {
  return revoking.value
    ? revokeVersion({ ...reference, version: revoking.value }, input)
    : revokePackage(reference, input);
}

// 重新加载失败时旧的内容还留着，原因弹出来说
watch(
  () => load.error,
  (error) => error && detail.value && showProblem(error),
);
usePolling(
  () => reload(true),
  () => versions.value.some(isSettling),
);
void reload();
</script>

<template>
  <div v-loading="load.loading && !detail" class="package-detail">
    <template v-if="detail">
      <PageHeader
        :title="detail.display_name"
        :crumbs="[{ label: t('menus.packages'), to: { name: ROUTE_NAMES.packages } }]"
      >
        <template v-if="packageRevocable" #actions>
          <ElButton type="danger" plain @click="openRevoke()">
            {{ t('revoke.title.package') }}
          </ElButton>
        </template>
      </PageHeader>
      <div class="package-detail__facts">
        <span class="mono">{{ detail.id }}</span>
        <span>{{ t(`packages.type.${detail.type}`) }}</span>
        <span>{{ detail.publisher.display_name }}</span>
      </div>
      <p class="package-detail__summary">{{ detail.summary }}</p>
      <ElTable :data="versions" row-key="id">
        <!-- @vue-generic {VersionBrief} -->
        <ElTableColumn :label="t('packages.columns.version')" min-width="130">
          <template #default="{ row }">
            <RouterLink
              v-if="row.version"
              class="text-link mono"
              :to="versionLocation(packageId, row.version)"
            >
              {{ row.version }}
            </RouterLink>
          </template>
        </ElTableColumn>
        <!-- @vue-generic {VersionBrief} -->
        <ElTableColumn :label="t('packages.columns.status')" width="100">
          <template #default="{ row }">
            <VersionStatusTag v-if="row.status" :version="row" />
          </template>
        </ElTableColumn>
        <!-- @vue-generic {VersionBrief} -->
        <ElTableColumn :label="t('packages.columns.risk')" width="90">
          <template #default="{ row }"><RiskTag :risk="row.risk ?? null" /></template>
        </ElTableColumn>
        <!-- @vue-generic {VersionBrief} -->
        <ElTableColumn :label="t('packages.columns.size')" width="90">
          <template #default="{ row }">{{ formatBytes(row.size) }}</template>
        </ElTableColumn>
        <!-- @vue-generic {VersionBrief} -->
        <ElTableColumn
          :label="t('packages.columns.uploadedBy')"
          min-width="110"
          show-overflow-tooltip
        >
          <template #default="{ row }">
            {{ row.uploaded_by?.display_name ?? t('common.deletedAccount') }}
          </template>
        </ElTableColumn>
        <!-- @vue-generic {VersionBrief} -->
        <ElTableColumn :label="t('packages.columns.uploadedAt')" width="150">
          <template #default="{ row }">{{ formatTime(row.created_at) }}</template>
        </ElTableColumn>
        <!-- @vue-generic {VersionBrief} -->
        <ElTableColumn :label="t('packages.columns.publishedAt')" width="150">
          <template #default="{ row }">{{ formatTime(row.published_at) }}</template>
        </ElTableColumn>
        <!-- @vue-generic {VersionBrief} -->
        <ElTableColumn :label="t('common.actions')" width="130">
          <template #default="{ row }">
            <template v-if="row.id">
              <ElButton
                v-if="allowed(row).withdraw"
                link
                type="primary"
                @click="actions.withdraw(versionRef(packageId, row.version))"
              >
                {{ t('packages.withdraw.action') }}
              </ElButton>
              <ElButton
                v-if="allowed(row).restore"
                link
                type="primary"
                @click="actions.restore(versionRef(packageId, row.version))"
              >
                {{ t('packages.restore.action') }}
              </ElButton>
              <ElButton
                v-if="allowed(row).revoke"
                link
                type="danger"
                @click="openRevoke(row.version)"
              >
                {{ t('revoke.action') }}
              </ElButton>
            </template>
          </template>
        </ElTableColumn>
      </ElTable>
      <RevokeDialog
        v-if="session.isStaff"
        v-model="revokeOpen"
        :scope="revoking ? 'version' : 'package'"
        :subject="revoking ? `${packageId} ${revoking}` : packageId"
        :submit="submitRevoke"
        @revoked="reload()"
      />
    </template>
    <LoadFailure
      v-else-if="load.error"
      :error="load.error"
      :missing-text="t('errors.PACKAGE_NOT_FOUND')"
      @retry="reload()"
    />
  </div>
</template>

<style scoped lang="scss">
.package-detail {
  min-height: 240px;

  &__facts {
    display: flex;
    flex-wrap: wrap;
    gap: 4px 16px;
    margin-top: -8px;
    font-size: 13px;
    color: var(--ap-text-secondary);
  }

  &__summary {
    margin: 8px 0 16px;
    overflow-wrap: anywhere;
  }
}
</style>
