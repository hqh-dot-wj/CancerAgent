<script setup lang="ts">
import { ElAlert, ElButton, ElMessage, ElTable, ElTableColumn, vLoading } from 'element-plus';
import { computed, ref, shallowRef } from 'vue';
import { useI18n } from 'vue-i18n';
import { showProblem } from '@/api/problem';
import { getSigning, resignMetadata } from '@/api/signing';
import type { SigningRole, SigningStatus } from '@/api/types';
import CopyButton from '@/components/common/CopyButton.vue';
import EmptyState from '@/components/common/EmptyState.vue';
import LoadFailure from '@/components/common/LoadFailure.vue';
import PageHeader from '@/components/common/PageHeader.vue';
import StatusTag from '@/components/common/StatusTag.vue';
import type { StatusTone } from '@/components/common/types';
import { useLatestLoad } from '@/composables/useLatestLoad';
import { useNow } from '@/composables/useNow';
import { usePolling } from '@/composables/usePolling';
import { formatTime, shortHash } from '@/utils/format';

/**
 * 签名索引的状态：四个角色的版本、最近签名和过期时间，等着发布的变动，最近一次失败的原因
 * （docs/design/store-v1.md 第 5 节）。有任务在跑、有变动等着发布时自动刷新。
 */
defineOptions({ name: 'SigningView' });

const HOUR_MS = 3_600_000;
const ROOT_WARN_HOURS = 1440;
const TARGETS_WARN_HOURS = 144;
const SNAPSHOT_WARN_HOURS = 36;
const TIMESTAMP_WARN_HOURS = 12;

/**
 * 离过期还剩这么多小时就提醒（5.1）。在线角色到这时候还没自动重签，说明重签出了问题；
 * root 是该开仪式人工重签了。
 */
const WARN_HOURS: Readonly<Record<SigningRole['role'], number>> = {
  root: ROOT_WARN_HOURS,
  targets: TARGETS_WARN_HOURS,
  snapshot: SNAPSHOT_WARN_HOURS,
  timestamp: TIMESTAMP_WARN_HOURS,
};

const { t } = useI18n();
const now = useNow();
const status = shallowRef<SigningStatus>();
const load = useLatestLoad();
const resigning = ref(false);
const working = computed(
  () => status.value !== undefined && (status.value.busy || status.value.pending_changes > 0),
);
/** 上一次加载失败了 */
let failing = false;

/** 自动刷新失败时旧的内容还留着，原因弹出来说；连着失败只说一次 */
async function reload(): Promise<void> {
  await load.run(getSigning, (next) => (status.value = next));
  if (load.error && status.value && !failing) {
    showProblem(load.error);
  }
  failing = load.error !== undefined;
}

function expiryTone(role: SigningRole): StatusTone | undefined {
  const left = Date.parse(role.expires_at) - now.value;
  if (left <= 0) {
    return 'danger';
  }
  return left < WARN_HOURS[role.role] * HOUR_MS ? 'warning' : undefined;
}

async function resign(): Promise<void> {
  resigning.value = true;
  try {
    status.value = await resignMetadata();
    ElMessage.success(t('signing.resignDone'));
  } catch (error) {
    showProblem(error);
  } finally {
    resigning.value = false;
  }
}

usePolling(reload, working);
void reload();
</script>

<template>
  <div v-loading="load.loading && !status" class="signing">
    <PageHeader :title="t('menus.signing')">
      <template v-if="status" #actions>
        <span v-if="status.pending_changes > 0" class="signing__pending">
          {{ t('signing.pending', { n: status.pending_changes }) }}
        </span>
        <ElButton type="primary" :loading="resigning || status.busy" @click="resign">
          {{ t('signing.resign') }}
        </ElButton>
      </template>
    </PageHeader>
    <template v-if="status">
      <ElAlert
        v-if="status.last_error"
        class="signing__error"
        type="error"
        :title="status.last_error"
        :closable="false"
        show-icon
      />
      <ElTable :data="status.roles" row-key="role">
        <!-- @vue-generic {SigningRole} -->
        <ElTableColumn prop="role" :label="t('signing.columns.role')" min-width="110" />
        <!-- @vue-generic {SigningRole} -->
        <ElTableColumn prop="version" :label="t('signing.columns.version')" width="80" />
        <!-- @vue-generic {SigningRole} -->
        <ElTableColumn :label="t('signing.columns.signedAt')" width="150">
          <template #default="{ row }">{{ formatTime(row.signed_at) }}</template>
        </ElTableColumn>
        <!-- @vue-generic {SigningRole} -->
        <ElTableColumn :label="t('signing.columns.expiresAt')" width="230">
          <template #default="{ row }">
            <span v-if="row.role" class="signing__expires">
              {{ formatTime(row.expires_at) }}
              <StatusTag
                v-if="expiryTone(row)"
                :tone="expiryTone(row)"
                :label="t(`signing.expiry.${expiryTone(row)}`)"
              />
            </span>
          </template>
        </ElTableColumn>
        <!-- @vue-generic {SigningRole} -->
        <ElTableColumn :label="t('signing.columns.threshold')" width="90">
          <template #default="{ row }">
            <template v-if="row.key_ids">{{ row.threshold }} / {{ row.key_ids.length }}</template>
          </template>
        </ElTableColumn>
        <!-- @vue-generic {SigningRole} -->
        <ElTableColumn :label="t('signing.columns.keys')" min-width="200">
          <template #default="{ row }">
            <div v-for="key in row.key_ids" :key="key" class="signing__key">
              <span class="mono" :title="key">{{ shortHash(key) }}</span>
              <CopyButton :text="key" :label="t('signing.copyKey')" />
            </div>
          </template>
        </ElTableColumn>
        <template #empty><EmptyState :text="t('signing.empty')" /></template>
      </ElTable>
    </template>
    <LoadFailure v-else-if="load.error" :error="load.error" @retry="reload" />
  </div>
</template>

<style scoped lang="scss">
.signing {
  min-height: 240px;

  &__pending {
    margin-right: 8px;
    font-size: 13px;
    color: var(--ap-text-secondary);
  }

  &__error {
    margin-bottom: 12px;
  }

  &__expires {
    display: inline-flex;
    gap: 8px;
    align-items: center;
  }

  &__key {
    display: flex;
    gap: 6px;
    align-items: center;
  }
}
</style>
