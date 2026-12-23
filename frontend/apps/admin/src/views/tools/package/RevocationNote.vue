<script setup lang="ts">
import { formatDateTime } from '@agent-platform/shared';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import type { PackageRevocationOut } from '@/api/packages';

/** 版本被吊销的原因、仓库管理员写的说明和时间，红色；紧跟在「已吊销」后面（store-v1.md 12.2） */
defineOptions({ name: 'RevocationNote' });

const props = defineProps<{
  revocation: PackageRevocationOut;
}>();

const { t } = useI18n();
const text = computed(() => {
  const { note } = props.revocation;
  const reason = t(`toolPackage.revocation.reasons.${props.revocation.reason}`);
  return note ? t('toolPackage.revocation.withNote', { reason, note }) : reason;
});
</script>

<template>
  <span class="revocation-note">
    <span class="revocation-note__text">{{ text }}</span>
    <time class="revocation-note__time" :datetime="revocation.revoked_at">
      {{ formatDateTime(revocation.revoked_at) }}
    </time>
  </span>
</template>

<style scoped lang="scss">
.revocation-note {
  display: inline-flex;
  flex-wrap: wrap;
  gap: 0 8px;
  align-items: baseline;
  font-size: 13px;
  line-height: 20px;

  &__text {
    color: var(--el-color-danger);
    overflow-wrap: anywhere;
  }

  &__time {
    color: var(--ap-text-secondary);
  }
}
</style>
