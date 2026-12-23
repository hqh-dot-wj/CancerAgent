<script setup lang="ts">
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import type { TotpSecret } from '@/api/types';
import CopyButton from '@/components/common/CopyButton.vue';
import { qrImage, QUIET_ZONE } from './qr';

/** 两步验证的密钥：二维码给验证器扫，扫不了的手动输入下面的密钥 */
const props = defineProps<{
  secret: TotpSecret;
}>();

const { t } = useI18n();
const image = computed(() => qrImage(props.secret.otpauth_uri));
const viewBox = computed(() => {
  const side = image.value.size + QUIET_ZONE * 2;
  return `${-QUIET_ZONE} ${-QUIET_ZONE} ${side} ${side}`;
});
</script>

<template>
  <div class="totp-secret">
    <svg
      class="totp-secret__qr"
      :viewBox="viewBox"
      role="img"
      :aria-label="t('totp.qr')"
      shape-rendering="crispEdges"
    >
      <path :d="image.path" fill="#000" />
    </svg>
    <div class="totp-secret__manual">
      <code class="mono">{{ secret.secret }}</code>
      <CopyButton :text="secret.secret" :label="t('totp.copySecret')" />
    </div>
  </div>
</template>

<style scoped lang="scss">
.totp-secret {
  display: flex;
  flex-direction: column;
  gap: 8px;
  align-items: center;
  width: 100%;

  // 深色主题里也要白底黑格，不然扫不出来
  &__qr {
    width: 176px;
    height: 176px;
    background: #fff;
    border: 1px solid var(--ap-border-color);
    border-radius: 6px;
  }

  &__manual {
    display: flex;
    gap: 8px;
    align-items: center;
    max-width: 100%;
    font-size: 13px;
    line-height: 1.5;
  }
}
</style>
