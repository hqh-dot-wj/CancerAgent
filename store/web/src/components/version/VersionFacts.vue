<script setup lang="ts">
import { ElAlert, ElDescriptions, ElDescriptionsItem } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import { RouterLink } from 'vue-router';
import type { VersionDetail } from '@/api/types';
import CopyButton from '@/components/common/CopyButton.vue';
import RiskTag from '@/components/package/RiskTag.vue';
import VersionStatusTag from '@/components/package/VersionStatusTag.vue';
import { packageLocation } from '@/router/routes';
import { formatBytes, formatTime, shortHash } from '@/utils/format';

/** 版本的基本信息，页头下面这一块；吊销的在最上面写明原因和说明 */
const props = defineProps<{
  version: VersionDetail;
}>();

const { t } = useI18n();
const revocation = computed(() => {
  const info = props.version.revocation;
  if (!info) {
    return undefined;
  }
  const reason = t(`revoke.reason.${info.reason}`);
  return {
    title: t(info.revoked_at ? 'revoke.revokedFor' : 'revoke.revokingFor', { reason }),
    note: info.note ?? '',
    by: info.revoked_by.display_name ?? t('common.deletedAccount'),
    time: info.revoked_at ? formatTime(info.revoked_at) : '',
  };
});
const reasons = computed(() =>
  props.version.status === 'in_review'
    ? props.version.review_reasons.map((reason) => t(`reviews.reason.${reason}`))
    : [],
);
</script>

<template>
  <div class="version-facts">
    <ElAlert
      v-if="revocation"
      class="version-facts__revoked"
      type="error"
      :title="revocation.title"
      :closable="false"
      show-icon
    >
      <p v-if="revocation.note" class="version-facts__note">{{ revocation.note }}</p>
      <p class="version-facts__by">{{ revocation.by }} {{ revocation.time }}</p>
    </ElAlert>
    <ElDescriptions :column="4">
      <ElDescriptionsItem :label="t('packages.columns.status')">
        <VersionStatusTag :version="version" />
      </ElDescriptionsItem>
      <ElDescriptionsItem :label="t('packages.columns.risk')">
        <RiskTag :risk="version.risk" />
      </ElDescriptionsItem>
      <ElDescriptionsItem :label="t('packages.columns.type')">
        {{ t(`packages.type.${version.package.type}`) }}
      </ElDescriptionsItem>
      <ElDescriptionsItem :label="t('packages.columns.publisher')">
        {{ version.package.publisher.display_name }}
      </ElDescriptionsItem>
      <ElDescriptionsItem :label="t('packages.packageId')" :span="2">
        <RouterLink class="text-link mono" :to="packageLocation(version.package.id)">
          {{ version.package.id }}
        </RouterLink>
      </ElDescriptionsItem>
      <ElDescriptionsItem :label="t('packages.columns.uploadedBy')">
        {{ version.uploaded_by.display_name ?? t('common.deletedAccount') }}
      </ElDescriptionsItem>
      <ElDescriptionsItem :label="t('packages.columns.uploadedAt')">
        {{ formatTime(version.created_at) }}
      </ElDescriptionsItem>
      <ElDescriptionsItem label="SHA-256" :span="2">
        <span class="version-facts__hash">
          <span class="mono" :title="version.sha256">{{ shortHash(version.sha256) }}</span>
          <CopyButton :text="version.sha256" :label="t('packages.copyHash')" />
        </span>
      </ElDescriptionsItem>
      <ElDescriptionsItem :label="t('packages.columns.size')">
        {{ formatBytes(version.size) }}
      </ElDescriptionsItem>
      <ElDescriptionsItem :label="t('packages.columns.publishedAt')">
        {{ formatTime(version.published_at) }}
      </ElDescriptionsItem>
      <ElDescriptionsItem v-if="version.withdrawn_at" :label="t('packages.withdrawnAt')" :span="4">
        {{ formatTime(version.withdrawn_at) }}
      </ElDescriptionsItem>
      <ElDescriptionsItem v-if="reasons.length > 0" :label="t('reviews.columns.reasons')" :span="4">
        {{ reasons.join(t('common.listSeparator')) }}
      </ElDescriptionsItem>
    </ElDescriptions>
  </div>
</template>

<style scoped lang="scss">
.version-facts {
  padding: 16px 16px 4px;
  background: var(--ap-bg-surface);
  border: 1px solid var(--ap-border-color);
  border-radius: 6px;

  &__revoked {
    margin-bottom: 16px;
  }

  &__note {
    margin: 0;
    overflow-wrap: anywhere;
    white-space: pre-wrap;
  }

  &__by {
    margin: 4px 0 0;
  }

  &__hash {
    display: inline-flex;
    gap: 6px;
    align-items: center;
  }
}
</style>
