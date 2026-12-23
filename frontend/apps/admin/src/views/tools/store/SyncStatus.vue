<script setup lang="ts">
import { useCan } from '@agent-platform/auth';
import { formatDateTime } from '@agent-platform/shared';
import { ElBadge, ElButton, ElPopover } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import { RouterLink, type RouteLocationRaw } from 'vue-router';
import type { StoreStatusOut } from '@/api/store';
import StatusTag from '@/components/common/StatusTag.vue';
import { ROUTE_NAMES } from '@/router/routes';
import RevocationNote from '../package/RevocationNote.vue';
import { HEALTH_TONES, syncTimeText } from './syncState';
import { useStoreSync } from './useStoreSync';

/**
 * 仓库页头右侧的同步状态（store-v1.md 12.1）：短词，悬停或聚焦时看上次成功的时间、有效期、失败原因和
 * 最近吊销；最近有吊销时状态上有一个红点。「立即同步」要 tool.install，正在同步时是加载态，跑完 emit synced。
 */
defineOptions({ name: 'StoreSyncStatus' });

const props = defineProps<{
  status: StoreStatusOut;
}>();

const emit = defineEmits<{
  synced: [];
}>();

const POPOVER_WIDTH = 340;

const { t, te } = useI18n();
const { has } = useCan();
const sync = useStoreSync(() => emit('synced'));

const label = computed(() =>
  t(`toolStore.sync.health.${props.status.health}`, {
    time: syncTimeText(props.status.last_success_at),
  }),
);
/** 失败原因：错误种类的文案，后面接后端给的说明 */
const reason = computed(() => {
  const { last_error_code: code, last_error_message: detail } = props.status;
  const key = `toolStore.sync.errors.${code}`;
  const message = code && te(key) ? t(key) : '';
  return message && detail ? t('tools.problemWithDetail', { message, detail }) : message || detail;
});
const revocations = computed(() => props.status.recent_revocations);
const explained = computed(
  () => Boolean(props.status.last_success_at || reason.value) || revocations.value.length > 0,
);

function toolRoute(toolId: string): RouteLocationRaw {
  return { name: ROUTE_NAMES.toolDetail, params: { toolId } };
}
</script>

<template>
  <div class="sync-status">
    <ElPopover trigger="hover" placement="bottom-end" :width="POPOVER_WIDTH" :disabled="!explained">
      <template #reference>
        <span class="sync-status__state" :class="{ 'is-explained': explained }" tabindex="0">
          <ElBadge class="sync-status__badge" is-dot :hidden="revocations.length === 0">
            <StatusTag :tone="HEALTH_TONES[status.health]" :label="label" />
          </ElBadge>
        </span>
      </template>
      <div class="sync-status__detail">
        <dl class="sync-status__facts">
          <template v-if="reason">
            <dt>{{ t('toolStore.sync.error') }}</dt>
            <dd class="sync-status__reason">{{ reason }}</dd>
          </template>
          <dt>{{ t('toolStore.sync.lastSuccess') }}</dt>
          <dd>{{ formatDateTime(status.last_success_at) }}</dd>
          <dt>{{ t('toolStore.sync.expiresAt') }}</dt>
          <dd>{{ formatDateTime(status.expires_at) }}</dd>
        </dl>
        <section v-if="revocations.length > 0" class="sync-status__revocations">
          <h4 class="sync-status__heading">{{ t('toolStore.sync.revocations') }}</h4>
          <ul class="sync-status__list">
            <li v-for="item in revocations" :key="`${item.tool_id}@${item.version}`">
              <span class="sync-status__tool">
                <RouterLink class="sync-status__link" :to="toolRoute(item.tool_id)">
                  {{ item.tool_name }}
                </RouterLink>
                {{ item.version }}
              </span>
              <RevocationNote :revocation="item" />
            </li>
          </ul>
        </section>
      </div>
    </ElPopover>
    <ElButton v-if="has('tool.install')" :loading="sync.running.value" @click="sync.start">
      {{ t('toolStore.sync.now') }}
    </ElButton>
  </div>
</template>

<style scoped lang="scss">
.sync-status {
  display: flex;
  gap: 12px;
  align-items: center;

  &__state {
    display: inline-flex;
    border-radius: 4px;

    &.is-explained {
      cursor: help;
    }
  }

  // 默认是 inline-block，会比标签高出一截，红点和标签对不齐
  &__badge {
    display: inline-flex;
  }

  &__detail {
    display: flex;
    flex-direction: column;
    gap: 12px;
    font-size: 13px;
    line-height: 20px;
  }

  &__facts {
    display: grid;
    grid-template-columns: max-content minmax(0, 1fr);
    gap: 4px 16px;
    margin: 0;

    dt {
      color: var(--ap-text-secondary);
    }

    dd {
      margin: 0;
      overflow-wrap: anywhere;
    }
  }

  .sync-status__reason {
    color: var(--el-color-danger);
  }

  &__revocations {
    padding-top: 12px;
    border-top: 1px solid var(--el-border-color-lighter);
  }

  &__heading {
    margin: 0 0 6px;
    font-size: 13px;
    font-weight: 600;
    color: var(--ap-text-primary);
  }

  &__list {
    display: flex;
    flex-direction: column;
    gap: 8px;
    padding: 0;
    margin: 0;
    list-style: none;

    li {
      display: flex;
      flex-direction: column;
    }
  }

  &__link {
    color: var(--el-color-primary);
    text-decoration: none;

    &:hover {
      text-decoration: underline;
    }
  }
}
</style>
