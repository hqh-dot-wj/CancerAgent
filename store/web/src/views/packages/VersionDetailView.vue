<script setup lang="ts">
import { ElButton, ElMessage, vLoading } from 'element-plus';
import { computed, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { useRouter } from 'vue-router';
import { revokeVersion } from '@/api/packages';
import { showProblem } from '@/api/problem';
import { recheckVersion } from '@/api/reviews';
import type { RevokeInput, VersionDetail } from '@/api/types';
import ConfirmAction from '@/components/common/ConfirmAction.vue';
import LoadFailure from '@/components/common/LoadFailure.vue';
import PageHeader from '@/components/common/PageHeader.vue';
import RevokeDialog from '@/components/package/RevokeDialog.vue';
import { useVersionActions } from '@/components/package/useVersionActions';
import { versionActions } from '@/components/package/versionStatus';
import VersionContent from '@/components/version/VersionContent.vue';
import VersionFacts from '@/components/version/VersionFacts.vue';
import { useVersion } from '@/composables/useVersion';
import { packageLocation, reviewLocation, ROUTE_NAMES } from '@/router/routes';
import { useSessionStore } from '@/stores/session';

/** 版本详情：检查报告、审核意见、清单、权限摘要、文件，和这个人能做的操作（store-v1.md 第 13 节） */
defineOptions({ name: 'VersionDetailView' });

const { t } = useI18n();
const router = useRouter();
const session = useSessionStore();
const page = useVersion();
const { withdraw, restore } = useVersionActions(() => page.reload());
const revoking = ref(false);

const allowed = computed(() => page.detail && versionActions(page.detail, session));
const crumbs = computed(() => {
  const pkg = page.detail?.package;
  const list = { label: t('menus.packages'), to: { name: ROUTE_NAMES.packages } };
  return pkg ? [list, { label: pkg.display_name, to: packageLocation(pkg.id) }] : [list];
});

async function recheck(version: VersionDetail): Promise<void> {
  await recheckVersion(version.id);
  ElMessage.success(t('review.recheckDone'));
  await page.reload();
}

function submitRevoke(input: RevokeInput) {
  return revokeVersion(page.reference, input);
}

// 重新加载失败时旧的内容还留着，原因弹出来说
watch(
  () => page.load.error,
  (error) => error && page.detail && showProblem(error),
);
</script>

<template>
  <div v-loading="page.load.loading && !page.detail" class="version-detail">
    <template v-if="page.detail">
      <PageHeader :title="page.title" :crumbs="crumbs">
        <template #actions>
          <ElButton
            v-if="session.isStaff && page.detail.status === 'in_review'"
            type="primary"
            @click="router.push(reviewLocation(page.detail.package.id, page.detail.version))"
          >
            {{ t('review.action') }}
          </ElButton>
          <ConfirmAction
            v-if="allowed?.recheck"
            :label="t('review.recheck')"
            :message="t('review.recheckWarning')"
            @confirm="recheck(page.detail)"
          />
          <ElButton v-if="allowed?.withdraw" @click="withdraw(page.reference)">
            {{ t('packages.withdraw.action') }}
          </ElButton>
          <ElButton v-if="allowed?.restore" @click="restore(page.reference)">
            {{ t('packages.restore.action') }}
          </ElButton>
          <ElButton v-if="allowed?.revoke" type="danger" plain @click="revoking = true">
            {{ t('revoke.action') }}
          </ElButton>
        </template>
      </PageHeader>
      <VersionFacts :version="page.detail" />
      <VersionContent :version="page.detail" :reference="page.reference" />
      <RevokeDialog
        v-if="session.isStaff"
        v-model="revoking"
        scope="version"
        :subject="`${page.detail.package.id} ${page.detail.version}`"
        :submit="submitRevoke"
        @revoked="page.reload()"
      />
    </template>
    <LoadFailure
      v-else-if="page.load.error"
      :error="page.load.error"
      :missing-text="t('errors.VERSION_NOT_FOUND')"
      @retry="page.reload()"
    />
  </div>
</template>

<style scoped lang="scss">
.version-detail {
  min-height: 240px;
}
</style>
