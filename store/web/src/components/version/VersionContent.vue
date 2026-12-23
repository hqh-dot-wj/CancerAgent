<script setup lang="ts">
import { ElTabPane, ElTabs, vLoading } from 'element-plus';
import { computed, shallowRef, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { useRoute, useRouter } from 'vue-router';
import { getChanges } from '@/api/packages';
import type { Changes, VersionDetail, VersionRef } from '@/api/types';
import EmptyState from '@/components/common/EmptyState.vue';
import LoadFailure from '@/components/common/LoadFailure.vue';
import { useLatestLoad } from '@/composables/useLatestLoad';
import CheckReports from './CheckReports.vue';
import FileBrowser from './FileBrowser.vue';
import FileDiffs from './FileDiffs.vue';
import OverviewPanel from './OverviewPanel.vue';
import ReviewHistory from './ReviewHistory.vue';
import { defaultTab, VERSION_TABS } from './tabs';

/**
 * 一个版本的全部内容，版本详情和审核页共用（docs/design/store-v1.md 4.7、第 13 节）。
 * 看的是哪个页签、哪个文件、哪一行都在地址里，刷新、发给别人看到的一样；
 * 文件和差异共用 path，在差异里看到的文件切到「文件」还是它。
 */
const props = defineProps<{
  version: VersionDetail;
  reference: VersionRef;
}>();

const { t } = useI18n();
const route = useRoute();
const router = useRouter();

/** 结构检查通过以后才有清单，才能看文件、和上一个版本比较；重新检查的时候也看不了 */
const inspected = computed(
  () => props.version.status !== 'checking' && props.version.manifest !== null,
);
const changes = shallowRef<Changes>();
const comparing = useLatestLoad();

const tab = computed({
  get: () => VERSION_TABS.find((name) => name === route.query.tab) ?? defaultTab(props.version),
  set: (name) => open({ tab: name }),
});
const path = computed(() => String(route.query.path ?? ''));
const line = computed(() => Number(route.query.line) || 0);

function open(query: Record<string, string | undefined>): void {
  void router.replace({ query: { ...route.query, ...query } });
}

/** 换文件时去掉行号：它是上一个文件的 */
function openFile(next: string): void {
  open({ path: next, line: undefined });
}

function locate(next: string, at: number): void {
  open({ tab: 'files', path: next, line: at > 0 ? String(at) : undefined });
}

function compare(): Promise<void> {
  return comparing.run(
    () => getChanges(props.reference),
    (found) => (changes.value = found),
  );
}

// 重新检查、重新上传以后再比一次
watch(
  () => inspected.value && `${props.version.id} ${props.version.permissions_sha256}`,
  (comparable) => {
    changes.value = undefined;
    if (comparable) {
      void compare();
    }
  },
  { immediate: true },
);
</script>

<template>
  <ElTabs v-model="tab" class="version-content">
    <ElTabPane name="overview" :label="t('version.tab.overview')">
      <LoadFailure v-if="comparing.error" :error="comparing.error" @retry="compare" />
      <OverviewPanel :version="version" :changes="changes" />
    </ElTabPane>
    <ElTabPane name="checks" :label="t('version.tab.checks')" lazy>
      <CheckReports :checks="version.checks" :openable="inspected" @locate="locate" />
    </ElTabPane>
    <ElTabPane name="files" :label="t('version.tab.files')" lazy>
      <FileBrowser
        v-if="inspected"
        :key="version.id"
        :version="reference"
        :path="path"
        :line="line"
        @select="openFile"
      />
      <EmptyState v-else :text="t('files.notInspected')" />
    </ElTabPane>
    <ElTabPane name="diff" :label="t('version.tab.diff')" lazy>
      <EmptyState v-if="!inspected" :text="t('files.notInspected')" />
      <div v-else v-loading="comparing.loading" class="version-content__diff">
        <LoadFailure v-if="comparing.error" :error="comparing.error" @retry="compare" />
        <FileDiffs
          v-else-if="changes?.base_version"
          :version="reference"
          :changes="changes"
          :path="path"
          @select="openFile"
          @outdated="compare"
        />
        <EmptyState v-else-if="!comparing.loading" :text="t('diff.noBase')" />
      </div>
    </ElTabPane>
    <ElTabPane name="reviews" :label="t('version.tab.reviews')" lazy>
      <ReviewHistory :reviews="version.reviews" :version-id="version.id" />
    </ElTabPane>
  </ElTabs>
</template>

<style scoped lang="scss">
.version-content {
  margin-top: 8px;

  &__diff {
    min-height: 120px;
  }
}
</style>
