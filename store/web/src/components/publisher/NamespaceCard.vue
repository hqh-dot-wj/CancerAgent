<script setup lang="ts">
import { ElButton } from 'element-plus';
import { computed, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import { showProblem } from '@/api/problem';
import { claimNamespace, revokeNamespace, verifyNamespace } from '@/api/publishers';
import type { Namespace } from '@/api/types';
import ConfirmAction from '@/components/common/ConfirmAction.vue';
import CopyButton from '@/components/common/CopyButton.vue';
import StatusTag from '@/components/common/StatusTag.vue';
import { useNow } from '@/composables/useNow';
import { formatTime } from '@/utils/format';

/**
 * 一个命名空间：状态和操作；还没验证的列出要加的 TXT 记录（docs/design/store-v1.md 4.3）。
 * 发布者的负责人能验证、重新申领，仓库管理员只能收回。
 */
const props = defineProps<{
  publisher: string;
  namespace: Namespace;
  asAdmin: boolean;
  /** 发布者停用以后不能再申领、验证 */
  disabled: boolean;
}>();

const emit = defineEmits<{
  changed: [];
}>();

const { t } = useI18n();
const now = useNow();
const running = ref(false);

const state = computed(() => {
  const { status, expires_at: expiresAt, verifying } = props.namespace;
  if (status !== 'pending') {
    return status;
  }
  if (verifying) {
    return 'verifying';
  }
  return expiresAt !== null && Date.parse(expiresAt) <= now.value ? 'expired' : 'pending';
});
const TONES = {
  pending: 'warning',
  verifying: 'primary',
  expired: 'info',
  verified: 'success',
  revoked: 'info',
} as const;
const canOperate = computed(() => !props.asAdmin && !props.disabled);
const canVerify = computed(() => canOperate.value && state.value === 'pending');
const canClaim = computed(
  () => canOperate.value && (state.value === 'expired' || state.value === 'revoked'),
);
const record = computed(() => {
  const { record_name: host, record_value: value } = props.namespace;
  const waiting = state.value === 'pending' || state.value === 'verifying';
  return waiting && value !== null
    ? [
        { label: t('namespaces.recordName'), text: host, copy: t('namespaces.copyName') },
        { label: t('namespaces.recordValue'), text: value, copy: t('namespaces.copyValue') },
      ]
    : [];
});

/** 上次验证没通过的原因；正在重新验证时不显示旧的 */
const failure = computed(() =>
  state.value === 'pending' || state.value === 'expired' ? props.namespace.last_error : null,
);

async function run(task: () => Promise<unknown>): Promise<void> {
  running.value = true;
  try {
    await task();
  } catch (error) {
    showProblem(error);
  } finally {
    running.value = false;
    emit('changed');
  }
}

async function revoke(): Promise<void> {
  await revokeNamespace(props.namespace.name);
  emit('changed');
}
</script>

<template>
  <li class="namespace-card">
    <div class="namespace-card__head">
      <span class="namespace-card__name mono">{{ namespace.name }}</span>
      <StatusTag :tone="TONES[state]" :label="t(`namespaces.status.${state}`)" />
      <span v-if="namespace.verified_at && state === 'verified'" class="namespace-card__meta">
        {{ formatTime(namespace.verified_at) }}
      </span>
      <div class="namespace-card__actions">
        <ElButton
          v-if="canVerify"
          type="primary"
          size="small"
          :loading="running"
          @click="run(() => verifyNamespace(namespace.name))"
        >
          {{ t('namespaces.verify') }}
        </ElButton>
        <ElButton
          v-if="canClaim"
          size="small"
          :loading="running"
          @click="run(() => claimNamespace(publisher, namespace.name))"
        >
          {{ t('namespaces.reclaim') }}
        </ElButton>
        <ConfirmAction
          v-if="asAdmin && namespace.status !== 'revoked'"
          :label="t('namespaces.revoke')"
          :title="t('namespaces.revokeTitle', { name: namespace.name })"
          :message="t('namespaces.revokeWarning')"
          type="danger"
          link
          @confirm="revoke"
        />
      </div>
    </div>
    <dl v-if="record.length > 0" class="namespace-card__record">
      <template v-for="item in record" :key="item.label">
        <dt>{{ item.label }}</dt>
        <dd>
          <span class="mono">{{ item.text }}</span>
          <CopyButton :text="item.text" :label="item.copy" />
        </dd>
      </template>
      <template v-if="namespace.expires_at">
        <dt>{{ t('namespaces.expiresAt') }}</dt>
        <dd>{{ formatTime(namespace.expires_at) }}</dd>
      </template>
    </dl>
    <p v-if="failure" class="namespace-card__error">
      {{ failure }}
      <span class="namespace-card__meta">{{ formatTime(namespace.last_checked_at) }}</span>
    </p>
  </li>
</template>

<style scoped lang="scss">
.namespace-card {
  padding: 14px 16px;

  &__head {
    display: flex;
    gap: 12px;
    align-items: center;
    min-height: 24px;
  }

  &__name {
    font-weight: 600;
  }

  &__meta {
    font-size: 13px;
    color: var(--ap-text-secondary);
  }

  &__actions {
    flex: none;
    margin-left: auto;
  }

  &__record {
    display: grid;
    grid-template-columns: max-content minmax(0, 1fr);
    gap: 8px 16px;
    padding: 12px 16px;
    margin: 12px 0 0;
    line-height: 20px;
    background: var(--ap-bg-muted);
    border-radius: 6px;

    dt {
      color: var(--ap-text-secondary);
    }

    dd {
      display: flex;
      gap: 8px;
      align-items: center;
      margin: 0;
    }
  }

  &__error {
    margin: 8px 0 0;
    color: var(--el-color-danger);
    overflow-wrap: anywhere;
  }
}
</style>
