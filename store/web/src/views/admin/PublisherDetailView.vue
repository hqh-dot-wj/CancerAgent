<script setup lang="ts">
import { ElButton, ElTabPane, ElTabs, vLoading } from 'element-plus';
import { ref, shallowRef, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { RouterLink, useRoute } from 'vue-router';
import { isNotFound, showProblem } from '@/api/problem';
import { getPublisher, revokePublisher } from '@/api/publishers';
import type { Publisher, RevokeInput } from '@/api/types';
import EmptyState from '@/components/common/EmptyState.vue';
import LoadFailure from '@/components/common/LoadFailure.vue';
import PageHeader from '@/components/common/PageHeader.vue';
import StatusTag from '@/components/common/StatusTag.vue';
import RevokeDialog from '@/components/package/RevokeDialog.vue';
import MemberPanel from '@/components/publisher/MemberPanel.vue';
import NamespacePanel from '@/components/publisher/NamespacePanel.vue';
import StatusAction from '@/components/publisher/StatusAction.vue';
import { useLatestLoad } from '@/composables/useLatestLoad';
import { ROUTE_NAMES } from '@/router/routes';

/** 一个发布者的命名空间和成员，仓库管理员用；停用、吊销全部包也在这里（store-v1.md 第 13 节） */
defineOptions({ name: 'PublisherDetailView' });

const { t } = useI18n();
const name = String(useRoute().params.publisher);
const publisher = shallowRef<Publisher>();
const load = useLatestLoad();
const tab = ref<'namespaces' | 'members'>('namespaces');
const assigning = ref(false);
const inviting = ref(false);
const revoking = ref(false);

function reload(): Promise<void> {
  return load.run(
    () => getPublisher(name),
    (found) => (publisher.value = found),
  );
}

function submitRevoke(input: RevokeInput) {
  return revokePublisher(name, input);
}

// 重新加载失败时旧的内容还留着，原因弹出来说
watch(
  () => load.error,
  (error) => error && publisher.value && showProblem(error),
);
void reload();
</script>

<template>
  <div v-loading="load.loading && !publisher" class="publisher-detail">
    <template v-if="publisher">
      <PageHeader
        :title="publisher.display_name"
        :crumbs="[{ label: t('menus.publishers'), to: { name: ROUTE_NAMES.publishers } }]"
      >
        <template #actions>
          <StatusAction :publisher="publisher" @changed="publisher = $event" />
          <ElButton v-if="publisher.package_count > 0" type="danger" plain @click="revoking = true">
            {{ t('revoke.title.publisher') }}
          </ElButton>
        </template>
      </PageHeader>
      <div class="publisher-detail__facts">
        <span class="mono">{{ publisher.name }}</span>
        <StatusTag
          :tone="publisher.status === 'active' ? 'success' : 'info'"
          :label="t(`publishers.status.${publisher.status}`)"
        />
        <StatusTag v-if="publisher.is_new" tone="primary" :label="t('publishers.isNew')" />
        <RouterLink
          class="text-link"
          :to="{ name: ROUTE_NAMES.packages, query: { publisher: publisher.name } }"
        >
          {{ t('publishers.packageCount', { n: publisher.package_count }) }}
        </RouterLink>
      </div>
      <ElTabs v-model="tab" class="publisher-detail__tabs">
        <ElTabPane name="namespaces" :label="t('menus.namespaces')">
          <div class="publisher-detail__bar">
            <ElButton type="primary" @click="assigning = true">
              {{ t('namespaces.assign') }}
            </ElButton>
          </div>
          <NamespacePanel
            v-model:adding="assigning"
            :publisher="publisher.name"
            as-admin
            :disabled="publisher.status === 'disabled'"
          />
        </ElTabPane>
        <ElTabPane name="members" :label="t('menus.members')" lazy>
          <div class="publisher-detail__bar">
            <ElButton type="primary" @click="inviting = true">
              {{ t('members.inviteOwner') }}
            </ElButton>
          </div>
          <MemberPanel
            v-model:inviting="inviting"
            :publisher="publisher.name"
            as-admin
            :disabled="publisher.status === 'disabled'"
          />
        </ElTabPane>
      </ElTabs>
      <RevokeDialog
        v-model="revoking"
        scope="publisher"
        :subject="`${publisher.display_name} ${publisher.name}`"
        :submit="submitRevoke"
        @revoked="reload"
      />
    </template>
    <EmptyState v-else-if="isNotFound(load.error)" :text="t('errors.PUBLISHER_NOT_FOUND')" />
    <LoadFailure v-else-if="load.error" :error="load.error" @retry="reload" />
  </div>
</template>

<style scoped lang="scss">
.publisher-detail {
  min-height: 240px;

  &__facts {
    display: flex;
    flex-wrap: wrap;
    gap: 4px 12px;
    align-items: center;
    margin-top: -8px;
    font-size: 13px;
    color: var(--ap-text-secondary);
  }

  &__tabs {
    margin-top: 8px;
  }

  &__bar {
    display: flex;
    justify-content: flex-end;
    margin-bottom: 12px;
  }
}
</style>
