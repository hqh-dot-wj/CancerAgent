<script setup lang="ts">
import { useI18n } from 'vue-i18n';
import type { Changes, VersionDetail } from '@/api/types';
import EmptyState from '@/components/common/EmptyState.vue';
import ManifestPanel from './ManifestPanel.vue';
import PermissionChanges from './PermissionChanges.vue';
import PermissionSummary from './PermissionSummary.vue';

/** 概览：和上一个已发布版本相比的权限变化、权限摘要、清单。结构检查没通过的没有这些 */
defineProps<{
  version: VersionDetail;
  changes: Changes | undefined;
}>();

const { t } = useI18n();
</script>

<template>
  <div v-if="version.permissions && version.manifest" class="overview">
    <section v-if="changes?.base_version">
      <h2 class="overview__title">
        {{ t('permissions.comparedWith', { version: changes.base_version }) }}
      </h2>
      <PermissionChanges v-if="changes.permissions.length > 0" :changes="changes.permissions" />
      <p v-else class="overview__same">{{ t('permissions.same') }}</p>
    </section>
    <section>
      <h2 class="overview__title">{{ t('permissions.title') }}</h2>
      <PermissionSummary :permissions="version.permissions" />
    </section>
    <section>
      <h2 class="overview__title">{{ t('manifest.title') }}</h2>
      <ManifestPanel :manifest="version.manifest" />
    </section>
  </div>
  <EmptyState v-else :text="t('manifest.empty')" />
</template>

<style scoped lang="scss">
.overview {
  display: flex;
  flex-direction: column;
  gap: 24px;

  &__title {
    margin: 0 0 8px;
    font-size: 15px;
    font-weight: 600;
    line-height: 1.5;
  }

  &__same {
    margin: 0;
    color: var(--ap-text-secondary);
  }
}
</style>
