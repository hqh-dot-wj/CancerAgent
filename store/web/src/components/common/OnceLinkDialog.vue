<script setup lang="ts">
import { ElButton, ElDialog } from 'element-plus';
import { useI18n } from 'vue-i18n';
import type { InvitationCreated } from '@/api/types';
import { formatTime } from '@/utils/format';
import CopyButton from './CopyButton.vue';

/**
 * 邀请链接，后端只在创建时给一次。点遮罩、按 Esc 都不会关，免得没复制就丢了；关掉以后不留在页面里。
 */
defineProps<{
  invitation: InvitationCreated | undefined;
}>();

const visible = defineModel<boolean>({ required: true });

const { t } = useI18n();
</script>

<template>
  <ElDialog
    v-model="visible"
    :title="t('invitation.linkTitle')"
    width="560px"
    append-to-body
    destroy-on-close
    :close-on-click-modal="false"
    :close-on-press-escape="false"
    :show-close="false"
  >
    <template v-if="invitation">
      <p class="once-link__email">{{ invitation.email }}</p>
      <div class="once-link__box">
        <code class="once-link__url mono">{{ invitation.url }}</code>
        <CopyButton :text="invitation.url" :label="t('invitation.copyLink')" />
      </div>
      <p class="once-link__hint">
        {{ t('invitation.onceHint', { time: formatTime(invitation.expires_at) }) }}
      </p>
    </template>
    <template #footer>
      <ElButton type="primary" @click="visible = false">{{ t('common.close') }}</ElButton>
    </template>
  </ElDialog>
</template>

<style scoped lang="scss">
.once-link {
  &__email {
    margin: 0 0 8px;
    color: var(--ap-text-secondary);
    overflow-wrap: anywhere;
  }

  &__box {
    display: flex;
    gap: 8px;
    align-items: center;
    padding: 10px 12px;
    background: var(--ap-bg-muted);
    border-radius: 6px;
  }

  &__url {
    flex: 1;
    min-width: 0;
    color: var(--ap-text-primary);
    user-select: all;
  }

  &__hint {
    margin: 8px 0 0;
    font-size: 13px;
    color: var(--el-color-warning);
  }
}
</style>
