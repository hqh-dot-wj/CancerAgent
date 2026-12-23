<script setup lang="ts">
import { useCan } from '@agent-platform/auth';
import { formatDateTime } from '@agent-platform/shared';
import { ElButton, ElTableColumn } from 'element-plus';
import { computed, ref, shallowRef, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import type { PackageVersionItem } from '@/api/packages';
import type { ToolOut } from '@/api/tools';
import StatusTag from '@/components/common/StatusTag.vue';
import { useUserNames } from '@/composables/useUserNames';
import { useToolStore } from '@/stores/toolStore';
import HubTable from '@/views/models/shared/HubTable.vue';
import ActivateDialog from './ActivateDialog.vue';
import RevocationNote from './RevocationNote.vue';
import RiskTag from './RiskTag.vue';
import UpgradeDialog from './UpgradeDialog.vue';
import { preferredUpgrade } from './upgrades';
import { useToolPackage } from './useToolPackage';

/**
 * 从仓库装的工具的「版本」（store-v1.md 7.3、7.4、12.2）：保留着的版本，后装的在前，列出风险等级、状态、
 * 安装时间和安装人；被吊销的写明原因。有 tool.install 时，仓库里有更高的版本就能升级，每个保留的版本能切换，
 * 被吊销的不能。当前版本按版本号认：它被吊销以后状态是「已吊销」，但用的还是它。
 * 没换成多半是这一页旧了：页头也写着当前版本和新版本，和换成了一样 emit changed，由页面重新取工具；对话框和
 * 里面的原因留到关掉为止。
 */
defineOptions({ name: 'PackageVersionsTab' });

const props = defineProps<{
  tool: ToolOut;
}>();

const emit = defineEmits<{
  changed: [];
}>();

const { t } = useI18n();
const { has } = useCan();
const toolStore = useToolStore();
const { detail, load, reload } = useToolPackage(() => props.tool);
const installer = computed(() => has('tool.install'));
const versions = computed(() => detail.value?.versions ?? []);
const upgradeTarget = computed(() => preferredUpgrade(detail.value?.upgrades ?? []));
const upgradable = computed(
  () => installer.value && toolStore.enabled && upgradeTarget.value !== '',
);
const { nameOf } = useUserNames(() => versions.value.map((item) => item.installed_by));

const upgrading = ref(false);
const activating = ref(false);
/** 要切换到的版本，打开时记下。列表重新取过以后换成新的一行，列表里没有了就留着原来的 */
const target = shallowRef<PackageVersionItem>();

watch(versions, (rows) => {
  target.value = rows.find((row) => row.version === target.value?.version) ?? target.value;
});

function isCurrent(row: Partial<PackageVersionItem>): boolean {
  return row.version !== undefined && row.version === detail.value?.version;
}

function canActivate(row: Partial<PackageVersionItem>): boolean {
  return row.version !== undefined && !isCurrent(row) && row.status !== 'revoked';
}

function openActivate(row: PackageVersionItem): void {
  target.value = row;
  activating.value = true;
}
</script>

<template>
  <div class="package-versions">
    <div v-if="upgradable" class="package-versions__bar">
      <ElButton type="primary" @click="upgrading = true">
        {{ t('toolPackage.versions.upgradeTo', { version: upgradeTarget }) }}
      </ElButton>
    </div>
    <HubTable
      :rows="versions"
      :loading="load.loading"
      :failed="load.failed"
      :empty-text="t('toolPackage.versions.empty')"
      row-key="version"
      @retry="reload"
    >
      <!-- @vue-generic {PackageVersionItem} -->
      <ElTableColumn
        prop="version"
        :label="t('toolPackage.versions.columns.version')"
        min-width="120"
      />
      <!-- @vue-generic {PackageVersionItem} -->
      <ElTableColumn :label="t('toolPackage.risk')" width="100">
        <template #default="{ row }"><RiskTag :risk="row.risk" /></template>
      </ElTableColumn>
      <!-- @vue-generic {PackageVersionItem} -->
      <ElTableColumn :label="t('toolPackage.versions.columns.status')" min-width="260">
        <template #default="{ row }">
          <div v-if="row.version" class="package-versions__status">
            <StatusTag
              v-if="isCurrent(row)"
              tone="success"
              :label="t('toolPackage.versions.current')"
            />
            <StatusTag
              v-if="row.status === 'revoked'"
              tone="danger"
              :label="t('toolPackage.versions.revoked')"
            />
            <StatusTag v-else-if="!isCurrent(row)" :label="t('toolPackage.versions.retained')" />
            <RevocationNote v-if="row.revocation" :revocation="row.revocation" />
          </div>
        </template>
      </ElTableColumn>
      <!-- @vue-generic {PackageVersionItem} -->
      <ElTableColumn :label="t('toolPackage.versions.columns.installedAt')" width="180">
        <template #default="{ row }">
          {{ row.version ? formatDateTime(row.installed_at) : '' }}
        </template>
      </ElTableColumn>
      <!-- @vue-generic {PackageVersionItem} -->
      <ElTableColumn :label="t('toolPackage.versions.columns.installedBy')" width="140">
        <template #default="{ row }">{{ row.version ? nameOf(row.installed_by) : '' }}</template>
      </ElTableColumn>
      <!-- @vue-generic {PackageVersionItem} -->
      <ElTableColumn
        v-if="installer"
        :label="t('toolPackage.versions.columns.actions')"
        width="100"
      >
        <template #default="{ row }">
          <ElButton v-if="canActivate(row)" link type="primary" @click="openActivate(row)">
            {{ t('toolPackage.versions.activate') }}
          </ElButton>
        </template>
      </ElTableColumn>
    </HubTable>
    <UpgradeDialog
      v-if="detail && (upgradable || upgrading)"
      v-model="upgrading"
      :tool="tool"
      :pkg="detail"
      @changed="emit('changed')"
      @failed="emit('changed')"
    />
    <ActivateDialog
      v-if="installer && target"
      v-model="activating"
      :tool="tool"
      :target="target"
      @changed="emit('changed')"
      @failed="emit('changed')"
    />
  </div>
</template>

<style scoped lang="scss">
.package-versions {
  &__bar {
    display: flex;
    justify-content: flex-end;
    margin-bottom: 12px;
  }

  &__status {
    display: flex;
    flex-wrap: wrap;
    gap: 4px 8px;
    align-items: center;
  }
}
</style>
