<script setup lang="ts">
import { vLoading } from 'element-plus';
import { shallowRef } from 'vue';
import { useI18n } from 'vue-i18n';
import { listNamespaces } from '@/api/publishers';
import type { Namespace } from '@/api/types';
import EmptyState from '@/components/common/EmptyState.vue';
import LoadFailure from '@/components/common/LoadFailure.vue';
import { useLatestLoad } from '@/composables/useLatestLoad';
import { usePolling } from '@/composables/usePolling';
import NamespaceCard from './NamespaceCard.vue';
import NamespaceDialog from './NamespaceDialog.vue';

/** 一个发布者的命名空间：负责人自己的页面和仓库管理员的发布者详情共用。验证任务没跑完时自动刷新 */
const props = defineProps<{
  publisher: string;
  asAdmin: boolean;
  disabled: boolean;
}>();

/** 申领（分配）的弹窗，按钮在页头 */
const adding = defineModel<boolean>('adding', { required: true });

const { t } = useI18n();
const namespaces = shallowRef<Namespace[]>();
const load = useLatestLoad();

function reload(quiet = false): Promise<void> {
  return load.run(
    () => listNamespaces(props.publisher),
    (found) => (namespaces.value = found),
    quiet,
  );
}

usePolling(
  () => reload(true),
  () => (namespaces.value ?? []).some((item) => item.verifying),
);
void reload();
</script>

<template>
  <div v-loading="load.loading" class="namespace-panel">
    <LoadFailure v-if="load.error" :error="load.error" @retry="reload()" />
    <ul v-else-if="namespaces && namespaces.length > 0" class="namespace-panel__list">
      <NamespaceCard
        v-for="item in namespaces"
        :key="item.name"
        :publisher="publisher"
        :namespace="item"
        :as-admin="asAdmin"
        :disabled="disabled"
        @changed="reload()"
      />
    </ul>
    <EmptyState v-else-if="namespaces" :text="t('namespaces.empty')" />
    <NamespaceDialog
      v-model="adding"
      :publisher="publisher"
      :as-admin="asAdmin"
      @saved="reload()"
    />
  </div>
</template>

<style scoped lang="scss">
.namespace-panel {
  min-height: 120px;

  &__list {
    padding: 0;
    margin: 0;
    list-style: none;
    background: var(--ap-bg-surface);
    border: 1px solid var(--ap-border-color);
    border-radius: 6px;

    > :deep(li + li) {
      border-top: 1px solid var(--ap-border-color);
    }
  }
}
</style>
