<script setup lang="ts">
import { EMPTY_VALUE, formatDateTime } from '@agent-platform/shared';
import { ElButton } from 'element-plus';
import { computed, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import type { ToolOut } from '@/api/tools';
import StatusTag from '@/components/common/StatusTag.vue';
import ToolWarnings from '../ToolWarnings.vue';
import ConnectionDialog from './ConnectionDialog.vue';

/**
 * 连接卡片（toolhub-v1.md 12.4）：地址和凭据只显示脱敏提示；服务、协议、最近同步（失败时写原因）、
 * 最近一次调用失败的时间和原因、同步时的提示。「更换」要 tool.manage，已吊销的没有。
 */
defineOptions({ name: 'ConnectionCard' });

const props = defineProps<{
  tool: ToolOut;
  editable: boolean;
}>();

const emit = defineEmits<{
  changed: [];
}>();

const { t } = useI18n();
const replacing = ref(false);
const replaceable = computed(() => props.editable && props.tool.status !== 'revoked');

const authText = computed(() => {
  const { auth } = props.tool;
  const kind = t(`tools.form.authKinds.${auth.kind}`);
  const detail = [auth.header_names.join(', '), auth.hint].filter(Boolean).join(' · ');
  return detail ? `${kind} · ${detail}` : kind;
});

const serverText = computed(() => {
  const info = props.tool.server_info;
  const name = info?.title || info?.name;
  return [name, info?.version].filter(Boolean).join(' ') || EMPTY_VALUE;
});
</script>

<template>
  <section class="connection-card">
    <header class="connection-card__header">
      <h3 class="connection-card__title">{{ t('tools.connection.title') }}</h3>
      <ElButton v-if="replaceable" link type="primary" @click="replacing = true">
        {{ t('tools.connection.replace') }}
      </ElButton>
    </header>
    <dl class="connection-card__fields">
      <dt>{{ t('tools.connection.serverUrl') }}</dt>
      <dd>
        <code>{{ tool.server_url_hint ?? EMPTY_VALUE }}</code>
      </dd>
      <dt>{{ t('tools.connection.auth') }}</dt>
      <dd>{{ authText }}</dd>
      <dt>{{ t('tools.connection.server') }}</dt>
      <dd>{{ serverText }}</dd>
      <dt>{{ t('tools.connection.protocol') }}</dt>
      <dd>{{ tool.protocol_version ?? EMPTY_VALUE }}</dd>
      <dt>{{ t('tools.connection.lastSynced') }}</dt>
      <dd class="connection-card__sync">
        <span>{{ formatDateTime(tool.last_synced_at) }}</span>
        <StatusTag
          v-if="tool.sync_status === 'failed'"
          tone="danger"
          :label="t('tools.state.failed')"
        />
        <span
          v-if="tool.sync_status === 'failed' && tool.last_sync_error"
          class="connection-card__error"
        >
          {{ tool.last_sync_error }}
        </span>
      </dd>
      <template v-if="tool.last_call_error_at">
        <dt>{{ t('tools.connection.lastCallError') }}</dt>
        <dd class="connection-card__sync">
          <span>{{ formatDateTime(tool.last_call_error_at) }}</span>
          <span class="connection-card__error">{{ tool.last_call_error ?? EMPTY_VALUE }}</span>
        </dd>
      </template>
    </dl>
    <ToolWarnings :warnings="tool.sync_warnings" />
    <ConnectionDialog
      v-if="replaceable"
      v-model="replacing"
      :tool="tool"
      @saved="emit('changed')"
    />
  </section>
</template>

<style scoped lang="scss">
.connection-card {
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding: 16px 20px;
  border: 1px solid var(--el-border-color-lighter);
  border-radius: 8px;

  &__header {
    display: flex;
    gap: 12px;
    align-items: center;
    justify-content: space-between;
  }

  &__title {
    margin: 0;
    font-size: 15px;
    font-weight: 600;
    line-height: 1.5;
    color: var(--ap-text-primary);
  }

  &__fields {
    display: grid;
    grid-template-columns: max-content minmax(0, 1fr);
    gap: 8px 24px;
    margin: 0;
    font-size: 14px;
    line-height: 22px;

    dt {
      font-size: 13px;
      color: var(--ap-text-secondary);
    }

    dd {
      min-width: 0;
      margin: 0;
      overflow-wrap: anywhere;
    }
  }

  &__sync {
    display: flex;
    flex-wrap: wrap;
    gap: 4px 8px;
    align-items: center;
  }

  &__error {
    font-size: 13px;
    color: var(--el-color-danger);
  }
}
</style>
