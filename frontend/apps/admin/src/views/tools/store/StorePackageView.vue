<script setup lang="ts">
import { useCan } from '@agent-platform/auth';
import { problemCode } from '@agent-platform/api-client';
import { TopRight } from '@element-plus/icons-vue';
import { ElButton, ElIcon, ElLink, ElTabPane, ElTabs, vLoading } from 'element-plus';
import { computed, ref, shallowRef, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { useRoute, useRouter } from 'vue-router';
import { getStorePackage, type StorePackageOut } from '@/api/store';
import EmptyState from '@/components/common/EmptyState.vue';
import PageHeader from '@/components/common/PageHeader.vue';
import { useLatestLoad } from '@/composables/useLatestLoad';
import { ROUTE_NAMES } from '@/router/routes';
import InstallBlocks from '../package/InstallBlocks.vue';
import PermissionSummary from '../package/PermissionSummary.vue';
import RiskTag from '../package/RiskTag.vue';
import VersionSelect from '../package/VersionSelect.vue';
import { showToolProblem, toolProblemText } from '../problems';
import InstallDialog from './InstallDialog.vue';
import PackageIcon from './PackageIcon.vue';
import PackageReadme from './PackageReadme.vue';
import { externalUrl } from './storeRoute';
import StoreVersionTable from './StoreVersionTable.vue';
import { useStoreVersion } from './useStoreVersion';

/**
 * 仓库里一个包的详情（/tools/store/:namespace/:name，要 tool.read；store-v1.md 12.1）：页头是图标、名称、
 * 包 ID、发布者、类型、风险等级；正文是选中版本的 README 和版本表；侧栏选版本、看它的权限摘要。
 * 「安装」要 tool.install，成功后跳到工具详情，没装成时包和选中的版本都重新取；装过的换成「查看已安装」。
 */
defineOptions({ name: 'StorePackageView' });

const EMPTY_KEYS: Readonly<Record<string, string>> = {
  STORE_NOT_ENABLED: 'toolStore.notEnabled',
  STORE_PACKAGE_NOT_FOUND: 'toolStore.detail.notFound',
};

const { t } = useI18n();
const { has } = useCan();
const route = useRoute();
const router = useRouter();

const packageId = computed(() => {
  const { namespace, name } = route.params;
  return namespace && name ? `${String(namespace)}/${String(name)}` : '';
});
const pkg = shallowRef<StorePackageOut>();
const selected = ref('');
const tab = ref('readme');
const installing = ref(false);
// 已经显示着包时再取失败只提示；第一次取失败由页面显示原因
const load = useLatestLoad({ onError: (error) => pkg.value && showToolProblem(error) });
const version = useStoreVersion(
  () => pkg.value?.id ?? '',
  () => selected.value,
);
const versionDetail = computed(() => version.detail.value);

/** 找不到、没启用仓库时是一句话；别的错误可以重试 */
const emptyKey = computed(() => EMPTY_KEYS[problemCode(load.error) ?? '']);
/** 一个包只装一份；版本全撤回、吊销了的没有可装的 */
const canInstall = computed(
  () =>
    has('tool.install') &&
    pkg.value?.installed === null &&
    pkg.value.versions.some((item) => item.status === 'published'),
);
const webUrl = computed(() => externalUrl(pkg.value?.web_url));

function accept(next: StorePackageOut): void {
  pkg.value = next;
  if (!next.versions.some((item) => item.version === selected.value)) {
    selected.value = next.latest_version ?? next.versions[0]?.version ?? '';
  }
}

function reload(): Promise<void> {
  const id = packageId.value;
  return load.run((signal) => getStorePackage(id, signal), accept);
}

function onInstallFailed(): void {
  void reload();
  void version.reload();
}

function openTool(toolId: string): void {
  void router.push({ name: ROUTE_NAMES.toolDetail, params: { toolId } });
}

// 离开这一页时参数会变成空的，那时不再拉
watch(
  packageId,
  (id) => {
    if (id === '') {
      return;
    }
    pkg.value = undefined;
    selected.value = '';
    installing.value = false;
    void reload();
  },
  { immediate: true },
);
</script>

<template>
  <div v-loading="!pkg && load.loading" class="store-package">
    <template v-if="pkg">
      <div class="store-package__header">
        <PackageIcon
          :package-id="pkg.id"
          :type="pkg.type"
          :version="pkg.latest_version"
          :has-icon="pkg.has_icon"
          large
        />
        <div class="store-package__heading">
          <PageHeader class="store-package__title" :title="pkg.display_name">
            <template #actions>
              <ElButton v-if="pkg.installed" @click="openTool(pkg.installed.tool_id)">
                {{ t('toolStore.viewInstalled') }}
              </ElButton>
              <ElButton v-else-if="canInstall" type="primary" @click="installing = true">
                {{ t('toolStore.install') }}
              </ElButton>
            </template>
          </PageHeader>
          <div class="store-package__facts">
            <code class="store-package__id">{{ pkg.id }}</code>
            <span>{{ pkg.publisher.display_name }}</span>
            <span>{{ t(`tools.types.${pkg.type}`) }}</span>
            <RiskTag v-if="pkg.risk" :risk="pkg.risk" />
            <ElLink
              v-if="webUrl"
              type="primary"
              :href="webUrl"
              target="_blank"
              rel="noopener noreferrer"
            >
              {{ t('toolStore.openStore') }}
              <ElIcon><TopRight /></ElIcon>
            </ElLink>
          </div>
        </div>
      </div>
      <p class="store-package__summary">{{ pkg.summary }}</p>
      <div class="store-package__body">
        <ElTabs v-model="tab" class="store-package__main">
          <ElTabPane name="readme" :label="t('toolStore.detail.readme')">
            <PackageReadme
              v-if="versionDetail"
              :package-id="pkg.id"
              :version="versionDetail.version"
              :available="versionDetail.has_readme"
            />
          </ElTabPane>
          <ElTabPane name="versions" :label="t('toolStore.detail.versions')" lazy>
            <StoreVersionTable
              v-model="selected"
              :versions="pkg.versions"
              :installed="pkg.installed?.version"
            />
          </ElTabPane>
        </ElTabs>
        <aside v-loading="version.load.loading" class="store-package__side">
          <VersionSelect v-model="selected" :versions="pkg.versions" />
          <template v-if="versionDetail">
            <PermissionSummary
              :permissions="versionDetail.permissions"
              :type="pkg.type"
              :risk="versionDetail.risk"
            />
            <InstallBlocks v-if="canInstall" :blocks="versionDetail.blocks" />
          </template>
          <EmptyState v-else-if="version.load.failed" :text="toolProblemText(version.load.error)">
            <ElButton link type="primary" @click="version.reload">
              {{ t('common.retry') }}
            </ElButton>
          </EmptyState>
        </aside>
      </div>
      <!-- 开着的时候别人先装了，对话框和里面的原因要留着 -->
      <InstallDialog
        v-if="canInstall || installing"
        v-model="installing"
        :pkg="pkg"
        :version="selected"
        @installed="openTool($event.id)"
        @failed="onInstallFailed"
      />
    </template>
    <template v-else-if="load.failed">
      <PageHeader :title="t('menus.toolStore')" />
      <EmptyState v-if="emptyKey" :text="t(emptyKey)" />
      <EmptyState v-else :text="t('common.loadFailed')">
        <ElButton link type="primary" @click="reload">{{ t('common.retry') }}</ElButton>
      </EmptyState>
    </template>
  </div>
</template>

<style scoped lang="scss">
.store-package {
  min-height: 240px;

  &__header {
    display: flex;
    gap: 16px;
    align-items: center;
  }

  &__heading {
    flex: 1;
    min-width: 0;
  }

  &__title {
    margin-bottom: 0;
  }

  &__facts {
    display: flex;
    flex-wrap: wrap;
    gap: 4px 16px;
    align-items: center;
    font-size: 13px;
    line-height: 20px;
    color: var(--ap-text-secondary);
  }

  &__id {
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    overflow-wrap: anywhere;
  }

  &__summary {
    margin: 12px 0 8px;
    font-size: 14px;
    line-height: 22px;
    color: var(--ap-text-primary);
  }

  &__body {
    display: grid;
    grid-template-columns: minmax(0, 1fr) 360px;
    gap: 32px;
    align-items: start;
  }

  &__side {
    display: flex;
    flex-direction: column;
    gap: 16px;
    min-height: 160px;
    padding: 16px;
    border: 1px solid var(--el-border-color-lighter);
    border-radius: 8px;
  }
}

@media (width <= 960px) {
  .store-package__body {
    grid-template-columns: minmax(0, 1fr);
  }
}
</style>
